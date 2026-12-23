<!-- SPDX-License-Identifier: LicenseRef-vam-mcp-1.0 -->

# UI control: what the `vam_core_ui_*` tools can and cannot do

This page lists the limits of the tools that drive VaM's on-screen controls, and what to do instead.
Each tool's full argument list is in [TOOLS.md](TOOLS.md).

| Tool | What it does |
| --- | --- |
| `vam_core_ui_tree` | Lists the widgets on screen: plugin panels and VaM's own buttons, toggles, sliders, text boxes and dropdowns. |
| `vam_core_ui_panel` | Opens (`mode: "open"`) or closes (`mode: "close"`) a plugin's panel, an atom's built-in panels or a main-menu tab. |
| `vam_core_ui_scroll` | Scrolls a panel's own scroll view. |
| `vam_core_ui_click` | Presses a button, or shows a dropdown's list. |
| `vam_core_ui_set` | Sets a toggle, slider, text field, dropdown or colour picker. |
| `vam_core_ui_file` | Drives VaM's own open/save file dialog. |

`vam_core_bindings` and `vam_core_invoke_binding` run a plugin's published commands without a widget;
see [Plugin commands](#plugin-commands-that-have-no-widget).

In short:

| Surface | Reachable? | Instead |
| --- | --- | --- |
| A plugin panel built with VaM's `UIDynamic` controls | Yes, while it is open | |
| VaM's own menus and panels (plain Unity controls) | Yes, while they are on screen | |
| VaM's security settings (plugins, Hub, web access) | Listed, never pressed or set | The user changes them in VaM; `vam_core_security_pref` reads them |
| VaM's native file dialog | Yes, with `vam_core_ui_file` | |
| A file browser that replaces it (BrowserAssist) | Its widgets, not `vam_core_ui_file` | `keyword` on the labels, or `vam_core_bindings` |
| Panels drawn with IMGUI (`OnGUI`) | No | The plugin's params, actions or commands |
| Mute, volume and audio-device controls | Refused here | `vam_core_audio_output` |

Every reply carries `modal`: `activeUI`, `gameMode`, and `fileBrowserOpen`, which is true while one of
VaM's file dialogs is open. An open file dialog blocks `ui_click` and `ui_set` until it is closed or
finished with `vam_core_ui_file`.

---

## Reading the widget tree

A bare `vam_core_ui_tree` lists whatever is on screen, which may be nothing. Open the panel first with
`vam_core_ui_panel`. Inactive widgets are not listed; `inactiveSkipped` counts them.

`total` is the number of matches even when `widgets` is cut to `limit` (40 by default), and
`truncated` says so.

### Narrowing to one owner

`scope` (`session`, `scene` or `atom`), `atom` (a uid) and `storable` (a plugin's storable id) narrow
the list. Each is optional, and together with `keyword` they all have to match. `total` counts the
narrowed set.

- A storable id such as `plugin#0_MyPlugin` is unique on one atom only: two Persons can each have one.
  Give `atom` with it to pick one.
- A widget has an owner only when it sits under a plugin's own panel (VaM's `customUI`). VaM's own
  controls have none, so `scope` and `storable` leave them out. `atom` alone, or with
  `scope: "atom"`, also matches a plain control built under that atom (its `hostAtom`).
- Only an unknown `scope` is refused (`bad_request`). An owner that matches nothing is a normal zero,
  and `ownerFilterMeans` explains it. Either the plugin's panel is not open, or the plugin builds its
  UI outside `customUI`.

**A plugin that builds its UI outside `customUI` cannot be filtered by owner at all.** BrowserAssist
is one: an unfiltered tree lists its buttons, and every owner-scoped query returns zero. Its widgets
can still be clicked. Find them with `keyword`, or use `vam_core_bindings`.

### `prefer` is a guess from the label

VaM does not record which action a button was built from. `prefer` names the owner's action or param
whose registered name matches the widget's label.

- `exact`: the names are equal, ignoring case. Use it as a route.
- `fuzzy`: one name contains the other, on word boundaries, and the shorter one has at least 4
  characters. A change from lower to upper case counts as a boundary, so "Reset" matches "ResetPose".
  Check it before you use it: `vam_core_invoke_action` fires whatever it named.
- `none`: click the widget.

### `interactable` is a constant for some widgets

`interactable` is VaM's real flag for buttons, toggles, sliders and plain text boxes. A plugin's text
field and colour picker, and every dropdown, always report `true`, because those controls carry no such
flag of their own.

A greyed-out dropdown or colour picker therefore looks usable in the tree. `ui_click` with `open: true`,
and `ui_set` on a dropdown with no label, check the dropdown's own button and refuse a greyed-out one.
`ui_set` on a labelled dropdown or a colour picker does not, and writes the value.

---

## Refs and labels

A `ref` is `ui_<id>`, where the id is Unity's id for the object. VaM reuses UI objects: a list that
scrolls shows a different row in the same object, so a ref can resolve and mean something else.

`ui_click` and `ui_set` therefore need the `label` you read with the ref, and compare it with the
widget's label now. A different label, or a ref that no longer resolves, is `stale_ref` and nothing is
pressed. A button that repeats per row, such as "Open Custom UI...", has a `context` in the tree (the
plugin it acts on); pass it to `ui_click` to have it checked too.

Read the tree again after the UI changes. A ref is good only while its panel stays built.

A widget with no label is refused (`bad_request`), because nothing could be checked. Set its param with
`vam_core_set_param` instead. A dropdown is the exception.

---

## Dropdowns

`ui_set` refuses a value that is not one of the dropdown's choices. If the value is not in the list yet,
the plugin's code that fills the list on opening runs first, as a user's click would run it. A plugin's
dropdown also takes its param's default, and any value when it offers nothing to choose from.

### Opening the list

`ui_click {ref, label, open: true}` shows the list, for example for a screenshot, and `open: false`
hides it. It chooses nothing. While the list is open its items are in the tree as plain buttons, and a
click on one chooses it. Prefer `ui_set`, which reads the choice back.

| Result | Meaning |
| --- | --- |
| `bad_request` | The widget is not a dropdown, `open` is not true or false, or the dropdown is greyed out. |
| `indeterminate` | The plugin's own open handler threw, so the list was not shown. |
| `readback_mismatch` | The list is not in the state you asked for, or the plugin's handler changed the value while it opened. In the second case the list stays open. |

### A dropdown with no label

A plugin can leave a dropdown's caption blank. The tree then lists it with `label: ""` and gives other
ways to name it:

- `value` is the current choice, and `display` is the text shown for it when that differs. `keyword`
  matches both for an unlabelled dropdown.
- `row` is the label of the nearest labelled plugin widget before it under the same parent, plus its
  position among the unlabelled ones after that label: `"Tracker 3 #1"`, `"Tracker 3 #2"`.

Pass `label: ""` and what the tree showed:

| The dropdown shows | To set it | To open its list |
| --- | --- | --- |
| a value | `ui_set {ref, label: "", current: "<value>", value: "<new>"}` | `ui_click {ref, label: "", value: "<value>", open: true}` |
| nothing | `ui_set {ref, label: "", row: "Tracker 3 #2", value: "<new>"}` | `ui_click {ref, label: "", row: "Tracker 3 #2", open: true}` |

`row` can be added to the first form for a stricter check. `row` alone is accepted only for an empty
dropdown. A different value or row is `stale_ref`, and nothing changes.

`row` counts only active plugin buttons, toggles, sliders, dropdowns and colour pickers. Spacers, text
fields and plain Unity controls are skipped. A dropdown with no labelled widget before it has no `row`,
so an empty one stays refused.

The confirm and audio checks read the choice, the row and, in the plugin, every choice in the list: a
dropdown that offers "Muted" is sent to `vam_core_audio_output` whichever way it moves.

What these checks cannot see:

- A plugin that reuses the dropdown for another row with the same value, or with the same row name and
  an empty value, cannot be told apart. Read the tree just before you set.
- Two rows with the same label cannot be told apart.

---

## Text fields

A plugin's text field has no label of its own in VaM: its label *is* the text it shows. `ui_set` looks
for the owner's text param with that name, so it works only while the field shows its param's own name,
and a successful set ends that. After it:

- the old ref is `stale_ref`, because the label changed;
- with a fresh ref, no param matches and the reply is `readback_mismatch`. The text on screen changed,
  but the plugin does not see it, and the next repaint drops it.

**Instead:** set the param with `vam_core_set_param`. While the text still matches, the tree names it in
`prefer.param`; `vam_core_describe_atom` lists it at any time.

A plain text box (in VaM's own menus) has no such limit. It is set and committed as Enter does. One
that belongs to a url param is written through that param. It takes a file (a path in the VaM folder, a
package address or a path on a local drive), not a web address or a network share.

---

## Seeing what a click did

`ui_click` compares the screen, and the owner's params when the widget has an owner, before and after
the press, in the same frame.

- `uiChange` counts the widgets that appeared and disappeared, with up to 8 examples of each.
- `observedChange` sums it up. `paramsCompared: false` means the widget has no owning plugin, so there
  were no params to compare; "none on screen" then does not mean that nothing happened.
- The compared params are numbers, toggles, choosers, urls, texts and colours. Anything a plugin keeps
  in a plain C# field is invisible.
- A handler that changes the UI in a later frame shows no change here. Read the tree again.

Do not press again only because no change was seen: many handlers do their work twice.

---

## Opening panels

### Session and scene plugins, and main-menu tabs

`tabShowing` reads back whether VaM's main menu shows the tab. With `storable`, the plugin's panel must
come up (`panelActive`), or the call is refused with `readback_mismatch`; other panels in that scope are
closed first and listed in `closedOthers`.

Without `storable`, `activeWidgets` is a count and not a guarantee. Zero means the tab was set and no
plugin widget is active in that scope: there may be no plugin, or another plugin's UI covers the tab.
Check with `vam_core_ui_tree`.

A freshly opened main menu switches back to its default tab some frames later. The tool therefore keeps
setting the tab for up to 5 seconds after the reply, and stops when it has held for 1 second
(`reassertPendingSec`). **Do not open another tab inside that window:** the two loops compete, and the
last one wins.

### An atom's panels

`scope: "atom"` selects the atom and opens its built-in panels (`tab` picks one), or with `storable` the
plugin's own panel on the **Plugins** tab. VaM builds a panel over several frames and sets its default
tab after the first, so the tool sets the tab after a frame and waits until it has held for 3 frames,
within 120 frames or 3 seconds. `tabReasserts` counts how often it had to set it again.

| Refusal | Cause |
| --- | --- |
| `precondition_failed` | VaM is in Play mode, which hides these panels: switch with `vam_core_set_mode {mode: "edit_mode"}`. Or the atom has no main controller. |
| `not_found` | No such atom or storable, the storable has no panel, or the atom has no Plugins tab. |
| `bad_request` | An unknown `tab`, or a `tab` other than "Plugins" together with `storable`. |
| `readback_mismatch` | The panel or its tab did not come up in time. The atom stays selected. |

---

## The file dialog

`vam_core_ui_file` drives whichever of VaM's five file dialogs is open. It never opens one: press the
button that does, such as "Load Scene..." or a plugin's "Load Profile...". With no dialog open, every
mode is refused with `precondition_failed`, and the refusal reports each part of the dialog and says
which one is missing.

**With BrowserAssist loaded, VaM's load dialog does not open.** BrowserAssist shows its own browser
instead, `modal.fileBrowserOpen` stays false, and there is nothing for this tool to drive. Use
BrowserAssist's own commands (`vam_core_bindings`), or load without a dialog: `vam_core_load_scene`,
`vam_core_apply_preset`, `vam_core_wear`.

| Mode | What it does |
| --- | --- |
| `state` | Which dialog is open (`browser`), where it is, what is selected, whether it takes a typed name (`takesTypedName`), the name in the field (`typedName`; VaM's Save Scene dialog fills one in), where a save would go (`targetPath`), whether a click confirms (`selectOnClick`), and the package shortcuts on screen. |
| `goto` | Opens a folder in the VaM install. |
| `shortcut` | Presses one of the dialog's package shortcuts, by its text or package. |
| `name` | Types a file name into a save dialog. |
| `pick` | Clicks one file by name. |
| `select` | Presses the dialog's confirm button. |
| `cancel` | Presses Cancel. Refused when the dialog was opened without a way to cancel, because VaM's button does nothing then. |

There is no mode that lists files. The dialog shows its rows in pages, so a listing would be a part that
looks like the whole. Find files with `vam_find_content`.

### Where it can go

- `goto` takes a folder inside the install. A folder inside `Saves/` must also pass the write check that
  the save tools use: not `Saves/vam_mcp` (this server's own folder), not an excluded folder, and not out
  of `Saves/` through a junction.
- `goto` refuses a package. `shortcut` is the way in. It finds the button on screen, so a creator filter
  or a search can hide it, as it would for a person. Folder shortcuts are refused: use `goto`, which
  checks the path.

`goto` and `shortcut` read back where the dialog is. A plugin can take over VaM's folder navigation (a
`gotoDirectoryHandler`), and VaM then never updates its current folder, so the reply is
`readback_mismatch` even if the plugin did navigate. An empty `currentPath` points at a path VaM does not
know (its log says "Directory doesn't exist"); an unchanged one points at such a plugin. The `shortcut`
reply also carries the button's `fullPath`, `packageFilter` and `flatten`, so you can judge for yourself.

### Choosing a file

- `name` works only on a save dialog. It takes a plain file name: no folder, no `..`, no character that
  Windows refuses.
- `pick` clicks only a file that the dialog is showing. A file that is hidden, filtered out or on another
  page is refused, and the refusal says so. The file name is matched with exact case first, then in any
  case, then by the label shown. Two files with one name in different subfolders are told apart by a path
  relative to the current folder, such as `sub/A.json`.
- On a dialog where a click confirms (`selectOnClick`, as VaM's load dialog), `pick` is the confirm and
  has the same rules as `select`.
- A file outside the current folder and its subfolders is refused: a plugin moved the dialog without VaM's
  own list.

### Confirming

`select`, and a `pick` that confirms, always need `confirm: true`. On a save dialog the confirm
**overwrites** the file, whatever the button is called.

- `select` with nothing selected is refused with `precondition_failed`. So is a save dialog with an empty
  name, even when a file is selected, because VaM saves under the typed name. A dialog that picks a folder
  is the exception: with an empty name it confirms the folder it is in.
- Inside `Saves/`, or for an existing file under a package's own `Saves` or `Custom` folder, nothing more is
  asked. A package is read-only, so confirming a file there is a read. A file elsewhere in a package
  does not pass this way.
- Anywhere else in the install, and in `Saves/vam_mcp`, pass the file as `target`, as the refusal gives
  it. Your client can then show which file is read or overwritten. A `target` with `..` in it is not
  accepted.
- A save must land in `Saves/` or `Custom/`, and never in `Saves/vam_mcp`. A save into a package,
  `AddonPackages`, `BepInEx` or `VaM_Data` is refused even with a `target`. So is anything outside the
  install.
- `browserClosed` says whether the dialog closed. A plugin can open it again from its own code.

**Junctions.** The check made at the confirm compares paths as text. It does not follow a symbolic link
or a directory junction, so a junction inside `Saves/` that points outside it would be followed when VaM
writes. `goto` does follow links and refuses such a folder, but it does not cover a dialog that a person
or a plugin moved there. The tools that take a path themselves, such as `vam_core_save`, are checked with
links followed.

---

## The confirm and audio checks read words

Both checks look at names. They catch the usual case, where a control says what it does. Neither is a
guarantee.

### Destructive names need `confirm: true`

A label that contains `delete`, `remove`, `overwrite`, `save`, `reset`, `clear`, `erase`, `quit`, `exit`,
`new scene`, `new empty` or `load`, in any case and inside any word, is refused with `confirm_required`
until you send `confirm: true`. For a dropdown, `ui_set` also reads the choice, so "Delete all" in a
dropdown called "Action" needs it too. Two exceptions:

- "Preset" does not count as `reset`. "Apply Preset" passes; "Reset Presets" does not.
- On a click, a label whose only match is a word starting with "load", and that ends in an ellipsis
  ("Load Profile..."), passes, because such a button normally opens a file dialog, and confirming that
  needs `confirm`. `pickerOpened` says whether one opened, and `warning` appears when none did: the plugin
  may have loaded at once, or opened its own list that loads on the next click. `ui_set` and plugin
  commands do not have this exception.

What it misses: a destructive control with another name, such as "Wipe", "Purge", "Start over", "X" or an
icon. What it catches for nothing: an ordinary "Save", which costs one extra argument.

### Audio output goes to its own tool

A name with one of these words is refused with `permission_denied`: `mute`, `volume`, `speaker`,
`audio device`, `audio output`, `output device`, `sound device`. Whole words count, so "Commute" and
"Volumetric" pass, and so does a body part's volume, such as "Breast Volume". `confirm` does not change
the refusal. `vam_core_audio_output` takes the same arguments in its modes `click`, `ui` and `binding`.
Mute, volume and audio-device changes have a tool of their own so that your MCP client can ask about them
separately.

The hub makes this check, and tells the plugin in VaM to make it again, because only the plugin can read
the choices of an unlabelled dropdown. A program that talks to the plugin without the hub is not checked.

Playing a sound is an ordinary control: "Play Ambient Audio" passes.

What it misses: another wording, such as "Sound level", "Silence" or "Headphones", or a slider with no
label. `vam_core_audio_info` reads the audio state.

---

## Plugin commands that have no widget

`vam_core_invoke_action` reaches the actions a plugin registers with VaM. Many plugins publish most of
their commands another way, through the actions-provider protocol of the Keybindings plugin.
BrowserAssist registers one action of its own and publishes about forty commands.

`vam_core_bindings` lists such commands, and `vam_core_invoke_binding` runs one.

- Running one needs `storable` as well as `name`. Several plugins publish the same name ("Open UI"). The
  name is matched exactly, with its case.
- The plugin builds the list on every request, so it can change with the plugin's state.
- Nothing observes the effect: a command has no param to compare (`observable: false`). Check with a
  capture or a read.
- Neither tool can be part of `vam_core_batch_read`.
- The name goes through the same two checks as a label. The audio check comes first, before the plugin is
  looked up.
- A command that the plugin marks as not interactable is refused.
- `probed` says how many storables were asked. Only those that answered are listed.

---

## IMGUI panels are out of reach

These tools address Unity UI objects. A panel drawn with IMGUI (`OnGUI`) has none, so nothing here can
list or press it. VPB's corner panel is an example.

Pressing one would mean sending a click to a screen position, with no way to check what was under it. A
wrong click that is reported as a success is worse than a refusal, so there is no such tool.
