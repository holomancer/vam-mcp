# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/): while the version is 0.x, a minor release may change the
tool surface; from 1.0, any backward-incompatible change to a tool, argument or result is a major
release.

## [Unreleased]

### Changed

- The plugin's hidden developer setting `testing.allowUnregisterPackage` is gone, with the test
  switch it turned on.
- Messages and tool descriptions no longer cite internal reference numbers.
- Many messages and tool descriptions were wrong, vague or pointed at names that don't exist. They now
  say what really happens and which tool to call next. No tool, argument, error code or reply
  field changed.
- `vam_core_ui_set` on a dropdown that has a label now asks for `confirm: true` when the choice being
  set reads destructive ("Delete all"), as it already did for a dropdown without one. Before, only the
  label was checked.

### Fixed

- `vam_process` hides a serial number or a Windows user name inside a VR driver's name, as it already
  did in the log lines it quotes.
- `vam_core_set_param`, and `vam_core_ui_set` on a dropdown, no longer report success for a value that
  isn't one of the choices. VaM stores any text there, so a typo read back as if it had worked. The
  value is now refused before anything is written, with the list of choices. A list that is only filled
  when you open it is filled first. The param's default is still accepted, and a param whose list is
  empty or offers only "None" (an asset's name while its file loads) still takes any text.
- Screenshots:
  - a set of views that gets stuck inside VaM no longer blocks the camera for good;
  - a set of views that is stopped part way puts the camera back and says so;
  - a square shot reports the scale it was really taken at;
  - your view comes back after a set of views, also in a scene where VaM moves the camera back to its
    old height after each move. Before, it could stay at one of the angles.
- `vam_core_camera` says in `viewRestored` whether your view really came back. Before, it always said
  it had. When it did not, `viewRestoreReason` says why if VaM gave a reason; saving a look with a
  framed thumbnail does the same.
- `vam_core_motion`: a new run is refused while the last one is still easing its target back to the
  start, and releasing the lease during that time leaves the target where it is.
- `vam_core_mesh_delta` measures in real metres on a Person whose scale isn't 1.
- `vam_core_watch` in hold mode reports the first bad frame by its position in the run, and refuses a
  tolerance that isn't a number. So do the other modes, for their own numbers.
- `vam_core_frames` counts frames later than the last whole second in the last one, and
  `segmentsNotKept` says how many sections came after its table was full.
- `vam_core_vam_log`: `afterErrorCount` and `afterMessageCount` count whole errors and messages, as VaM
  does, not lines, so a compile error comes back with its details. `limit` still counts lines. When it
  isn't known where the new messages start, `truncated` is true.
- `vam_core_pose_apply`, when VaM fails as it begins, answers that it failed and lets the next one
  run.
- `vam_core_get_transform` no longer says a controller that is Off is free to move: VaM ignores a move
  there.
- `vam_core_mount_package` and `vam_core_wear`:
  - `recovered` is true only when the rebuild itself worked;
  - a longer timeout is suggested only when time ran out, not when the item loaded and then vanished;
  - a slow frame rate no longer changes how long a package stays reserved for the call using it.
- Closing VaM's menu no longer brings back a panel that was open long before.
- `vam_core_ui_file` lists VaM's other file browsers even when the main one is missing, and
  `vam_core_ui_click` won't press a plain button or toggle before VaM's preferences have loaded, because
  it can't yet tell which ones are security settings. It says to retry.
- VPB tags: when VPB fails part way through a change, the reply says what VPB holds now, and a renamed
  tag keeps its category.
- When the hub dies while it is linked, the plugin tries again after 2 seconds. Before, it could wait
  up to 30.

## [1.2.0] - 2026-12-17

This release is about updates. The hub can now install a new release by itself. That is on by
default for the release zip's install, and you can turn it off. VaM's setup screen gets Update now
and Check now buttons, so you can update without asking your AI app. And when the hub and the plugin end up on different link
protocols, VaM can still take the update that brings them back together, where before it was
simply turned away.

Before you update:

- 1.1.0 can't install updates by itself, so install this one the usual way: ask your AI app to
  run `vam_mcp_update`, or run `vam-mcp update --apply`. A pip, uvx, source or Claude Desktop
  extension install is updated the way you installed it. From 1.2.0 on, a release zip install
  installs later updates by itself, and you can also press Update now in VaM.
- The hub and the plugin still speak the same link protocol as 1.1.0, so you can update them one
  at a time. A 1.1.0 plugin works with a 1.2.0 hub, and a 1.2.0 plugin with a 1.1.0 hub; the
  Updates section in VaM shows only when both halves are 1.2.0 or newer.
- Once you're on 1.2.0, later releases install by themselves. To keep updating by hand, set
  `auto_update = false` in `config.toml`, or press "Turn auto-update off" in VaM's setup screen.
- If you read the hub's log, a few lines about refused VaM connections are worded differently.
  The last item under Changed lists them.

### Added
- Auto-update, on by default. The hub installs a release its daily check found, by itself, the
  same way `vam_mcp_update` does, unless you set `auto_update = false` in `config.toml` (or
  `VAM_MCP_AUTO_UPDATE=false`); it also stays off while `update_check` is off. It works only for
  the release zip's install; a pip, uvx, source or Claude Desktop extension install is updated the
  way it was installed, and VaM's setup screen shows no auto-update switch for it. A release it
  applied or staged is not tried again; a failed one is retried after a day, even across a hub
  restart; and a version you rolled back is never installed again by itself, even when the file
  that remembers it was written by a newer version or can't be read for a moment. If that file
  is damaged, it installs nothing until you update or roll back by hand, and health says so. It
  installs only a release from this hub's own release source; one the update check's file names
  from anywhere else is left alone, and `vam_health` says so. A release that changes the link
  protocol between the hub and VaM is never installed while VaM runs; it waits until VaM is closed
  and then updates both halves together (and if no VaM lease file is known, it waits and health
  says so). A release that doesn't say which protocol it speaks (1.1.0 and older) is left to you.
  `vam_health` has a new `auto_update` block, shown while it is on or after it did
  something: whether it is on, what it last did and why (a plugin it staged while VaM ran reads
  `applied` once the hub has installed it), when it tries again, and whether the
  restart into a new version is waiting for your AI apps to disconnect. `vam-mcp doctor` shows
  the last result too. The `update` block in `vam_health` keeps its keys: for a release you
  rolled back from, `auto_update` is false and `how` says so and how you can still install it,
  and while the hub only waits to restart into a release it has installed, `how` says what that
  restart waits for instead of telling you to download the release again. The hub's log says
  once per version, at INFO, when auto-update leaves a release alone because you rolled back
  from it, its record already has a result for that version, or it comes from somewhere other
  than the releases the hub checks.
- Update controls inside VaM, for a plugin linked to a 1.2 or newer hub. VaM MCP's setup screen
  (F1, then "Open setup screen") has an Updates section: what is waiting, Update now, Check now,
  and buttons for `auto_update` and `update_check` that write `config.toml`. Update now installs
  both halves the same way `vam_mcp_update` does, without asking your AI app, since it is you
  pressing it in your own VaM; Check now asks GitHub at once and shows what it found, even with the
  daily check off. When a release is waiting and no AI app is connected, a small update panel opens
  by itself, once per version and state, with Update now, Not now and a way to the settings. A
  setting that an environment variable sets can't be changed from VaM, and the screen says so.
  When the hub has installed a release and only waits to restart into it, VaM says it is
  restarting, and Update now asks it again to restart as soon as nothing is using it. The message
  log line for a new release names the Update now button. A 1.1 plugin keeps working with a 1.2
  hub and shows none of this.
- An update-only link between halves on different link protocols. A VaM whose plugin proves the
  hub's token, but speaks another protocol, is no longer just turned away: the hub links it for
  updates only, so a 1.2 or newer plugin hears what is waiting and can ask for the update that
  fixes the mismatch, and nothing else (no tools, no plugin tools, VaM still shows as not
  connected); an older plugin says the versions differ, as it did before. `vam_health`
  says so, with a new `link_cause`, `update_only`: "VaM's plugin speaks protocol X; this hub
  speaks Y; VaM can still take updates". Anything that does not prove the token is refused
  exactly as before, and a link on the same protocol is unchanged, byte for byte.
- `VamMcpTools.cs` (library version 2): `InstantWhen` marks the calls of a Job tool that finish on
  their first step, such as a mode that only reads or an undo. Such a call answers at once, even
  while another of the plugin's jobs is running; before, it was refused as busy until that job
  finished. A plugin built with version 1 behaves as before.

### Changed
- When a release is waiting, `vam_health`'s `update.how` names the easy ways to install it: Update
  now in VaM's setup screen (when the plugin VaM runs is 1.2 or newer), asking your AI app
  (`vam_mcp_update`), or a command you can run for your kind of install, as VaM's message log
  does. Claude Desktop's extension gets no command, since it has none to run. It no longer says
  to download and extract the release zip by hand. `vam_health`'s update advice now shows the
  full path of your install's Python, which can include your Windows user name. `vam-mcp doctor`
  now says which half is behind and gives the same ways as its fix, and its verdict reads "all
  good; an update is waiting"; the exit code is unchanged.
- `update_check` and `auto_update` take effect without restarting the hub. The hub reads them
  again before each daily check and each auto-update pass, from `config.toml` when that is where
  they were set; a value set in the environment still wins. If `config.toml` stops being readable
  while the hub runs, the update settings the environment doesn't set count as off until it is
  fixed, and `vam_health` names the file (`auto_update.config_error`) rather than a setting.
- After a rollback from this version to 1.1, the 1.1 hub logs one warning that
  `VAM_MCP_FILE_KEYS is not a VaM MCP setting`. It is harmless: an AI app that started this
  version still passes that variable, which says which settings came from `config.toml`, to the
  hub it starts, and 1.1 ignores it.
- What a program dialling the hub's VaM port sees is unchanged, except that a VaM which proves the
  token on another protocol now gets the update-only link (above). The hub's own log lines and
  `vam_health` text for a refused connection changed in these cases (see Security for why): a
  protocol that is not a short plain word is written as "(unreadable)"; an unknown frame type is
  called unknown, without its name; a refusal reason is one line of at most 400 characters;
  deeply nested data reads "nested too deeply"; a connection reset before its handshake is done
  reads "channel closed before handshake"; and any other failure while accepting a connection
  names only the kind of error, with the hub's own place in the code but not the error's text.

### Fixed
- A `vam-mcp call` run from a Claude session that holds the VaM lease no longer gives that lease
  up when it finishes. Before, if no AI app of that session was connected to the hub, the call's
  exit released the lease, so a script holding VaM for a batch could lose it to the next session
  in line. A call now gives back only a lease it took itself, and not if the session has since
  released it and taken it again. The lease file gains an optional `hold_id` for this.
- A lease read that finds the lease file missing while another writer is replacing it no longer
  reads the lease as free. On Windows, under load, the file can be absent for a
  few milliseconds (up to 82 ms measured) while the replace is in progress, with its `.tmp` still
  beside it. The read now waits that out, within the same one-second window as before. Before,
  `vam_health` and `vam_lease status` could report a held lease as free for a moment, and the
  memory monitor could find no record of the VaM it watched and stop watching it. A lease file
  that never existed is still free at once, and so is one whose only trace is a `.tmp` at least
  3 seconds old, left by a writer that stopped before its replace.
- A command VaM MCP shows you to run (in update advice, `vam-mcp doctor`'s fixes, the hub's
  messages and `--help`) now runs when pasted into PowerShell. Before, a release zip's command
  always put its paths in quotes, which PowerShell rejects at the start of a line. Paths that need
  no quotes are now shown bare, so the line also runs in cmd; a path with a space goes in single
  quotes and the line starts with `& `, PowerShell's way to run it.
- Update advice no longer names `uvx vam-mcp@latest` or `pip install -U vam-mcp`. VaM MCP is not on
  PyPI, so both failed. A pip install is now told to reinstall from the new release's source.

### Security
- A program on your PC that does not have the hub's token can no longer write text of its choosing
  into the hub's log or into `vam_health`, which your AI app reads. When such a program dialled
  the hub's VaM port, the hub repeated the protocol it claimed, or the frame type it sent, word
  for word and at any length. Now a protocol that is not a short plain word reads
  "(unreadable)", and an unknown frame type is named only as unknown.
- A handshake dated a little ahead of the hub's clock can no longer be replayed once the hub has
  forgotten its nonce: a nonce is now kept for as long as its handshake still counts as fresh,
  to the last instant.
- A connection to the hub's VaM port that sends deeply nested data is now refused like any
  other bad handshake. Before, each such connection wrote an error with a full traceback to
  the hub's log and was left open. Any other unexpected error while accepting a connection is
  now handled the same way, and a refusal reason is always one line of at most 400 characters.
- If the hub itself fails while handling a VaM connection, `vam_health` now says it is a hub bug
  instead of suggesting a token mismatch, and the hub's log shows where it failed. A failure
  after VaM has proved the token is no longer counted as a refusal. A connection that is reset
  before its handshake is done (VaM closing mid-dial, a port scan) is reported as a connection
  that closed early, not as a hub bug.
- Until the hub proves it knows the token, the VaM plugin now sends it nothing but its own
  handshake. Before, if another program took the hub's port while the hub was restarting, VaM
  could send that program replies left over from the last connection (scene state, capture
  data) and its stall reports, which name atoms and storables. A reply that was on its way as
  one connection ended and the next began also no longer reaches the new connection: VaM writes
  each reply only to the connection it was checked against. In the same way, a press of an
  update button goes only to the hub whose heartbeat offered the buttons, never to a hub that
  connected after it.
- A request still waiting in VaM when its connection to the hub ends is now dropped with that
  connection. The hub had already told your AI app the call failed, so running it afterwards
  could apply it twice when the app retried.

## [1.1.0] - 2026-12-13

This release does two new things. BepInEx plugins can now publish their own tools, and installing
a package from the Hub brings its dependencies along. Two changes are worth a look when you update:
plugin tools have new names, and `vam_core_install_package` replies in a new shape. Both are under
Changed.

### Added
- BepInEx plugins (the ones in `BepInEx/plugins`) can publish their own tools through vam-mcp,
  with the same library file and the same approval as scene plugins. The approval list names such
  a plugin by its BepInEx name, version and GUID. Approving one gives it nothing new, because a
  BepInEx plugin already runs with full rights inside VaM; it only lets your agent call the tools
  the plugin declares. Plugin authors: "From a BepInEx plugin" in `examples/README.md` explains the
  differences from a scene plugin, and `plugins/app-tools-sample` is a complete example.
- `vam_core_install_package` installs a package's Hub dependencies in the same call. A `package`
  or a `.var` `resource` now also installs every dependency the Hub lists that isn't already in
  AddonPackages, through the same checks as the package itself. The reply lists each one as
  installed, already installed, skipped (paid, not hosted on the Hub, or unknown to the Hub) or
  failed, with the reason. One call installs at most 150 packages and 4 GiB of declared size, and
  it stops starting downloads after 5 failures or when the call is cancelled. Pass
  `dependencies: false` to install the package alone, as before.

### Changed
- Plugin tools are named and titled after the plugin, so they read as a group in your client's
  permission settings and their names stay the same between scenes and restarts:
  `vam_plugin_acme-echotools-echo_echo`, titled "EchoTools: Echo". A plugin loaded on several atoms
  publishes its tools once, with an `instance` argument that picks the copy, and one approval and
  one set of permission rules cover every copy. **Permission rules you set on the old names no
  longer match, so set them again.** Every plugin you approved asks for approval once more, because
  its tools gained the `instance` argument.
- `vam_core_install_package` with a `package` or `resource` now installs the dependencies too
  unless you pass `dependencies: false`, so one approval can install several packages. A package in
  a resource that holds several gets only its own dependencies. If a dependency fails, the reply is
  `ok: false` even though the package itself installed, so read `content` before giving up. In the
  `.var` replies, `dependencies` is now a list of rows (`package`, `status`, `reason`); the archive
  reply still lists plain names under that key. An older version (`Creator.Name.3`) installs on its
  own, because the Hub only lists the current version's dependencies.
- The hub checks a plugin tool's arguments against the schema the plugin declares, and refuses a
  call that doesn't fit before it reaches VaM. It checks a safe subset of JSON Schema: regular
  expressions, `format`, references and conditionals are skipped, which can only let more through,
  and a schema too big or deep to rebuild isn't checked at all. The plugin still checks its own
  input.
- `vam_core_capture` saves a shot you don't name a path for in `Saves/screenshots/vam-mcp/`, next
  to VaM's own screenshots folder, instead of `Saves/vam_mcp/screenshots/`. You and your agent can
  now save there by name too, which `Saves/vam_mcp` (VaM MCP's checkpoints and install records)
  still refuses. Mode `zoom` no longer needs a `path` either: like mode `view`, it picks one there
  and returns it. Shots already in the old folder stay where they are, and the hub no longer
  trims them.

## [1.0.1] - 2026-12-08

This release acts on feedback from the VaM Hub moderators. It removes one tool and one argument,
so check the Removed section if you used them.

### Removed
- `vam_core_export_person`. It copied a Person's mesh, textures and clothing out of VaM as loose
  files, which put creators' assets outside VaM.
- The `value` argument of `vam_core_security_pref`. It now only reads VaM's security settings.
  Changing them is up to you, in VaM's preferences.

### Changed
- If you turn off "Enable Hub" or "Enable Package Downloader" in VaM's security settings, vam-mcp
  respects that: Hub search and Hub installs stop, and the message tells you which setting to turn
  back on. Installing a file from your own computer still works.
- Requests to the Hub and GitHub now identify as `vam-mcp/<version>`.

### Security
- The bridge no longer uses reflection to change VaM's private security settings.

## [1.0.0] - 2026-12-04

The first public release. Highlights of the surface it ships (the full catalogue is
[docs/TOOLS.md](docs/TOOLS.md)):

### Added
- VPB tags and tag categories, the same actions for both, in three tools
  split by risk. `vam_adapter_vpb_tags` reads: `list_tags`, `get_item_tags`, `find_items`,
  `list_tag_categories` (VPB's named, coloured tag groups, with their tags and the tags in none).
  `vam_adapter_vpb_tag_edit` holds what another call undoes: `add_tags` / `remove_tags` on an
  item, `rename_tag` (with its "tag ..." children; categories kept; refused when it would merge),
  `create_tag_category`, `rename_tag_category`, `set_tag_category_color`, and
  `set_tag_category` / `clear_tag_category` (1 to 8 existing tags, one VPB transaction).
  `vam_adapter_vpb_tag_delete` holds what nothing undoes -- `delete_tag`, `delete_tag_category`,
  `merge_tags` -- and is client-gated: the careful permission profile always asks, `vam_invoke`
  and `vam-mcp call` refuse it, and each reply returns what rebuilds it (category, colour, the
  items a tag was on across VPB's whole link table, capped at 200, flagging what `add_tags`
  cannot put back). Every write is read back from VPB, then VPB's own gallery refresh runs (a
  panel still filtering on a removed tag is reported); an unknown tag is refused rather than created; a VPB without a call a mode needs
  refuses only that mode. The careful profile now allows `vam_adapter_vpb_tag_edit`.
- `vam_hub_resources`: find and judge VaM Hub content before installing it, free
  and paid, with VaM open or closed. `search` (one word works best; by `kind`, `category`,
  `creator`, `tag`; ranked by downloads or rating here, since the Hub's API ignores sort; paged),
  then per `resource` its `overview` (the creator's description, spoiler bodies included),
  `reviews`, `updates` (the changelog) and `detail` (package name, version, files, dependencies;
  a paid resource's package comes from its dependencies). Read-only, hub.virtamate.com only, no
  lease; the Hub's 18+ consent cookie is sent by default. A failed read is an error, never an
  empty answer; every reply carries the resource's Hub page `url`, is bounded as sent (non-ASCII
  counted as its escape) and has its Hub text scanned as untrusted.
- `vam_process {mode: "logs"}`: the shared 64,000-character budget now counts what is sent, so
  a log of CJK or emoji can no longer exceed it several times over.
- `vam_core_undo`: take back this session's newest `vam_core_set_param` or moving
  `vam_core_set_transform`, verified by read-back; a range VaM widened comes back with the value.
  Refused, with nothing written, after a scene load, when the atom was removed, or when the target
  changed since (`force: true` reverts anyway); a failed revert keeps the change on the stack.
  `mode: list` shows the stack and `mode: discard` drops the newest. Every recorded reply says
  `undo.recorded`; set_param's reply is now an object with `value` and `before`, and set_param
  takes the `{h,s,v}` colour get_param returns.
- `vam_core_export_person`: a Person's finished body for use outside VaM -- mesh (rest
  and posed), skin weights, bones, worn clothing, linked props (hair and hat CUAs, found by
  their link to the Person), textures as PNG and expression shapes (rest and skinned deltas) -- written
  to a new folder `Saves/vam_mcp/exports/<name>/` with an `export.json` manifest. `rest` zeroes the pose-control morphs; every
  morph and face param it changes is put back and verified (`notHeld`). A `rest` zero or a
  restore that VaM undid on a morph it drives every frame itself (soft-body and bone-angle
  drivers, the eyelids, a formula) is reported apart in `driven`, with the driver named, so `notHeld` means a morph something else kept from going back, or an asked-for value
  that did not take.
- `vam_core_frames start {trace: {source, target}}`: a raw per-frame trace of a VR device
  (`[CameraRig]:LeftHand`, `:Tracker1`), a body (`Person:hip`) or a controller against a target,
  taken at the end of every rendered frame and written as CSV under `Saves/vam_mcp/traces/` when
  the run ends (`trace.absolutePath`), for latency cross-correlation. Positions and quaternions in
  world space, the frame number, a double clock; an endpoint that never moved is named.
- Camera follow-ups: view-set angles `high` / `top` / `low` and numbers
  (`"45"`, `"45/10"`), `autoSearch` per angle and a fixed `distance`; `path` on place / orbit /
  frame captures the placed view inside the call; `shot` with `subjects` frames several atoms
  together; `thirds` (head on the upper third, lead room toward the front); `dof` + `aperture`
  focus VaM's own depth of field on the head without touching `focusDistance`; `mode: pov` with
  `viewer`, and `mode: scene-camera` from a WindowCamera. A framed look thumbnail sweeps yaw, takes
  `ignore` / `subjects` / `settle`, lifts the scene lighting for the shot (`liftLighting`, on by
  default), and never stores a thumbnail that misses the head; `frame` works on
  `vam_core_overwrite_look` too. The dock check is one view-set call
  ([docs/recipes/dock-check.md](docs/recipes/dock-check.md)).
- `vam-mcp call <tool> '<json>'` and `vam-mcp call --stream`: a script calls any hub tool
  through the same gates an agent meets, the lease included, and gets JSON back with `plugin
  call`'s exit codes. `--stream` answers one JSON request per stdin line on one hub connection, so
  a two-call operation's preview and commit can run in one script. Tools the user's MCP client
  gates by name are refused, with the route to ask for them.
- `vam_core_frames {mode: start|status|stop}` measures frame times inside VaM over a window of up to 20 minutes: p50/p95/p99, 1% low, hitch buckets, GC per window and on the 20 worst frames, a per-second series and the means of VaM's PerfMon times. `segments` splits a run by a plugin's own sections -- MacGruber's Benchmark subscenes -- so its per-scene figures can be checked against MacGruber's.
- `vam_core_ui_tree {includeText: true}` lists plain UI Text as read-only rows (a listed widget's own caption left out), and every plain row carries `hierarchy` (its root canvas, up to 4 named ancestors and its own GameObject name) and `hostAtom`; a `hierarchy` filter narrows to one panel. Built to read MacGruber's Benchmark results without screenshots.
- VaM's nine built-in benchmarks through `vam_process`: `launch {benchmark}` runs one as its
  shipped .bat does, `wait` returns this launch's `Benchmark complete.` figures (ms per frame,
  the mean per-frame FPS), the seconds after launch, a memory reading and whether prefs.json
  changed, and `close` keeps the result in `lastRun.benchmark`. Also `vam-mcp vam launch
  --benchmark`.
- A heavy scene load no longer ends in a timeout with the commit token spent: a `load_scene` or
  `restore` commit that outlives its wait answers `{state: "loading", loadId}`, the hub keeps
  listening, and `vam_process` status/wait (and `vam_health`) report it -- elapsed time and memory
  while it loads; then settle, recovery and total seconds, the bridge's verdict and a memory reading
  at the end. The bridge waits up to an hour for a scene to settle and remembers its last load
  (`last_load`). `vam_adapter_vpb_load_stats` reads VPB's own per-load timings from its log.
- VaM's memory, read by the hub through the operating system so it works while VaM is hung:
  `vam_process {mode: "memory"}` (one reading, or a window of up to 120 s), with the OS's own peak
  figures. A launch-time `monitor` records a whole run's memory and, with a limit, stops that VaM
  (its logs kept first, outside the lease lock; never under the user's own lease; it keeps the hub
  up while it runs, survives a hub restart, and reports a stop that did not take instead of dying).
  `close {keepLogs}` copies a run's logs -- VaM's, BepInEx's, VPB's, a Unity crash folder and the
  monitor's whole curve -- also after a crash. Unity's own heap figures ride the bridge's heartbeat. Also `vam-mcp vam
  memory` and `vam-mcp vam close --keep-logs`.
- Reproducible plugin builds by default: `scripts/build_plugin.py` compiles with Roslyn
  (`-deterministic+ -langversion:5`) and writes a build record that `--verify` rebuilds and
  compares; `--framework-csc` keeps the old compiler for machines without a .NET SDK. A
  manual-only release workflow attests the plugin and the Python packages
  ([docs/RELEASING.md](docs/RELEASING.md)).
- A shared hub that any number of MCP sessions use at once: each session's stdio server is a thin
  proxy that attaches to the hub over loopback. One link to the running VaM, and a lease so only
  one session changes VaM at a time.
- The live VaM control surface: params, transforms, poses, atoms, plugins, clothing and hair,
  presets, scenes (two-call load / overwrite / restore with checkpoints), the camera and captures,
  VaM's own UI panels and file dialog, audio inspection, and verification tools
  (`vam_core_watch` modes sample, until, stable and hold; `vam_core_mesh_delta`;
  `vam_core_capture` mode zoom).
- Content installs in one call, `vam_core_install_package`: a Hub package by name, a Hub resource
  by its id (including older `.vac` scenes and `.zip` archives), or a `.var`, `.vac`, `.zip` or
  folder you already have. Older archives are unpacked under strict rules, with a record of every
  file written so the install can be undone.
- `vam_core_audio_import`: put a sound file into the scene's audio clips.
- A commit takes its options from its preview: it names the target again, and must repeat
  `autoCheckpoint: false` and `merge: true` when the preview used them.
- The in-VaM setup screen: when the plugin cannot reach a working setup, VaM says which half is
  missing and what to do, with commands to copy (and the same words in VaM's message log, for VR).
- Plugin authors: a one-file helper library (`VamMcpTools.cs`, MIT), the MCP Tools Sample plugin,
  `vam-mcp plugin check` and `vam-mcp plugin call`, and the author guide in `examples/README.md`.
- Text read from VaM is scanned: prose (descriptions, logs, plugin messages) has hidden characters
  stripped and is capped; names come back unchanged; anything changed, or holding hidden or
  instruction-like content, is listed in an `untrusted` field on the result.
- `config.toml` beside the environment for settings, and `vam-mcp doctor` to check a setup.
- Plugin approvals persist by default, in `<state dir>/trust.json`.
- A plugin approval binds the tools the script declares (names, text, schemas, permission
  class), not its version: an update that keeps them stays approved, and one that changes
  any of them waits again, with `vam_trust_list` naming the tools added, removed or changed.
- Your MCP client's permissions are the only human gate. There is no arm step, and no operator
  switch for a plugin's audio or network use or for moving your view in VR: approving a plugin
  (`vam_trust_list`, `vam_trust_plugin`), the VR camera (`vam_core_camera_vr`) and the human
  lease (`vam_lease_human`, which lapses after 4 hours by default) are tools your client asks
  you about. Settings that are no longer read are ignored with a warning.
- `vam_core_audio_output`: the one tool that changes audio output state, so a client can gate it.
- `vam_core_ui_scroll`: scroll a plugin panel so a tall screen can be seen and captured.
- Tool hints that describe each tool's worst case, with the reason per tool.
- A capture path must be an image, so a screenshot cannot be written over a scene or other file.
- `vam-mcp connect <client>` prints each MCP client's snippet; `vam-mcp --version`.
- `vam_process`: launch and close VaM, recorded in the lease; a Claude Code session keeps the VaM it
  launched across a restart of its claude process.
- `vam_process {mode: "logs"}`: the last run's log files, read with VaM closed or
  after a crash, without the bridge or the lease: the launch's `-logFile` and its `.prev` copy,
  BepInEx's `LogOutput.log` and Unity's player log for a VaM the user started (the folder named by
  `VaM_Data\app.info`). Each file gives its path, size and UTC modified time, newest named; the last
  `limit` lines (default 50, max 500) of at most its last 1 MiB; and its crash markers (Unity's
  native crash block, managed exceptions, BepInEx errors) with line numbers as Select-String and an
  editor show them (a lone CR counts as a line break). Read-only, opened so a
  running VaM can go on writing. All files share a 64,000-character budget: past it the older
  files' lines go first, then markers other than crash markers, then the newest file's oldest
  lines, crash markers last, and `truncated` says what was cut.
- `vam_core_camera` (place, orbit, frame, view-set) takes `fov`: the desktop view's vertical field of
  view in degrees, 1 to 120, set through VaM's own monitor FOV setting (its slider follows) and read
  back; auto_reset puts it back with the view (`fovRestored`), and every move reports the `fov` it
  rendered at; `get` also reports VaM's FOV slider range (`fovSlider`). Refused
  in VR (the headset sets it) and while VaM's world UI is open (it renders at 40 then). `vam_core_capture`
  mode zoom takes the same `fov` and range (its cap was 90); mode view inherits the camera's.
- `vam_core_camera` frames an atom by name: `subject` on a move takes its body parts (never its
  handle bodies) as the key points, adds crown headroom (0.24 m x the subject's own scale, above
  the head along the neck) and fits frame / view-set in the camera plane. `shot` (full, cowboy,
  waist, chest, face) picks the parts and visibility is scored on them; `topFrac` keeps the top of
  the shot, centred on the hip; `controller` (framed at the body it drives) or `bodyPart` frames
  one part; `facing: subject` turns yaw 0 to the subject's front. `vam_core_save` mode look
  `frame: true` frames the thumbnail that way (head to upper thigh, from the front, at fov 40),
  saves, and puts the user's view and fov back. `get`'s `subjectHeightM` is now measured on the same
  anatomy (it counted the root handle at the floor and any held handle).

### Fixed
- `vam_invoke {name: vam_adapter_vpb_load_stats}` reads VPB's log as a direct call does; it sent the name to the bridge, which answered "unknown VaM tool".
- The content search walks each real folder once: a junction pointing back at its own parent listed one scene 64 times. A junction out of `AddonPackages` is still followed.
- A hub start that fails after binding the VaM port (provisioning the token, or attaching the lease) closes the listener and stops its workers; it left both running.
- A junction at a package's name is refused as "a link or junction"; it was reported as an unreadable existing file.
- `vam-mcp configure` no longer prints the old `VAM_MCP_TOKEN` (or any secret-named setting) when it replaces the client entry: the value shows as `<hidden>`.
- A folder install checks each entry against VaM MCP's private files before placing it only when the entry has another name (a hard link), which cut ~0.7 ms per file; every file is still checked when it is opened. A refusal for one entry names that entry by its path in the folder, a check that could not be made says whether the source or one of VaM MCP's own places could not be read, and "Try again" is said only when another program has the file open.
- `vam_process {mode: wait}` returns the scene load it was called during even when that load ends while the wait reads the lease; the outcome was dropped.
- A malformed `elapsedMs` in a plugin-stall event from the bridge is logged and dropped; it raised out of the event route.
- A plugin tool the user has not approved gets its trust denial before the lease: it used to take the lease, or be told `lease_held` while another session held it.
- A call whose session left before it ran, or while its lease was being taken, is `precondition_failed`, not `lease_held` with `retriable: true`: a departed session's retry can never succeed.
- Each op inside `vam_core_batch_read` now meets its own tool's input schema, as a direct call does: a wrong type, a value outside an enum, a number past a bound (`vam_core_find_morphs` `limit: 200`, whose maximum is 100, used to go through and be clamped), an unknown argument or a missing one refuses the batch with the tool's own message and the op's index (`batch_read: ops[1]: vam_core_find_morphs: limit: 200 is greater than the maximum of 100`), and nothing is sent. A renamed argument is now an unexpected argument, like any other unknown one. `vam_invoke` already checked its target.
- While the lease file cannot be read, `vam_health`'s lease block and `vam_lease status` no longer say `"available": true` beside `"readable": false`, which read as "free". The key is left out; `available: false` still means only that there is no lease file to coordinate on.
- A motion driver or frames run started as its session's last proxy leaves is stopped by the release, as it is for every other session: it is filed under the session that asked, not under an id no release matches.
- `scripts/live_smoke.py` no longer releases a lease whose status it could not read: an unreadable (or failed) `vam_lease status` is read again a few times, and if it stays unknown the run stops before taking the lease, saying why, and leaves the lease as it was. It used to release it at the end, which could drop the caller's own hold. `scripts/smoke_probe.py` had the same hole: with an unknown opening status it now leaves the lease as it is and says so. That stop now prints as its own line; it used to arrive wrapped in the MCP client's exception-group traceback.
- A lease read that meets another writer's update no longer reads as "free". On Windows such a read fails for a few milliseconds; it is now retried for up to a second, in a worker thread rather than on the hub's shared event loop. A lease file that still cannot be read is never treated as free: `vam_health` and `vam_lease status` say `readable: false` with the reason in `reasons.file` (and `vam-mcp lease status` exits 1), and lease-taking calls, the lease tools and `vam_process` refuse with `lease_held` (retriable), leaving the file as it was. Before, a launch, close, acquire or human lease whose locked read failed (possible after a stale lock was broken, or while another program held the file) could overwrite the holder, the queue and the VaM record (with its monitor and `lastRun`). A ready `vam_process wait` that cannot read the VR record says so in `reasons.vr`; VPB load stats say why their search is wider (`reasons.since`); a camera call refused because the launch record could not be read says so. A lease a leaving session could not release is logged and released again in the background (for up to ten minutes), so it does not sit in the queue blocking later sessions. A lease lock another writer keeps too long now refuses with `lease_held` (retriable) instead of an unclassified error. A corrupt file is still free and overwritten, as before.
- Hub processes no longer overwrite each other's lines in `hub-<port>.log`: every writer appends at the OS level (on Windows the spawner's `open(..., "ab")` was C-runtime append in the spawner only). A `hub serve` started by hand also logs to that file, including why it stopped, and the refused-handshake line no longer ends its explanation with two full stops. To restart the hub, run `hub stop` and then call any tool from a session.
- `vam-mcp hub stop` with sessions attached is prompt again: it no longer waits the full 5 s and warns "N call(s) still running" for every attached session. A client on the 2026-07-28 protocol keeps one `subscriptions/listen` stream open, and the stop counted it as a running call; a stream is not waited for, while a real tool call still is (and still produces the warning if it outlives the 5 s). The shutdown line now says whether a stop was requested or the hub was idle.
- The hub log stays whole even when the hub was started by a session that has been running since before an upgrade: the daemon now re-opens its own stdout and stderr to append, whatever handle its spawner gave it.
- A hub that loses a start race to another shared hub logs that at INFO ("another shared hub ... won the start race"), instead of an ERROR calling the winner "not a shared VaM MCP hub" and advising to stop it; a hub started while another was already up says so as a WARNING. A session that times out attaching to a hub that does hold the port, and `vam-mcp hub status` while a hub is still starting, say that too. The ERROR and its advice remain for a port held by anything else.
- A refused VaM dial-in now says which token VaM proved: the one in `claude_mcp/bridge_info.json` (and the pid that file names), the one in the plugin's BepInEx config, or neither. It also says what to do for that case. It names files only, never a token. The same sentence reaches `vam_health`. The hub logs each cause of refusal once, then at most every 10 minutes with a count, where it used to write one WARNING per 30 s redial. The first dial-in that authenticates afterwards logs how many were refused.
- A handshake whose proof, nonce or ts is not ASCII is refused like any wrong proof. It used to raise out of the accept path, so no refusal was recorded.
- A `lease_held` refusal now says it is retriable, in both the error text and its structure; it
  used to say "not retriable".
- One recovery item that never appears no longer takes the whole recovery budget: each item gets at most 20 s of what remains, so the rest are still tried. A load that did not recover (`recover:false`, nothing missing, or not committed) says why instead of reading as complete. The benchmark `units` say plainly that totTime is PerfMon's main-thread time, not the frame time.
- `ui_click`/`ui_set`/`ui_scroll` compare labels with CR LF and LF treated alike, and a label that really changed now says "label differs" with both texts (it blamed a virtualised list).
- `vam_core_load_scene`'s `cuaRisk` read a CustomUnityAsset's `SELF:/` as a package named SELF; it is now the scene's own package, checked like any other.
- A scene load no longer stays "loading" for up to an hour after VaM finished: the 3600 s ceiling is for VaM to commit the scene; the uid-settle check gets 60 s and the content recovery 120 s of their own (an unresolvable dependency held both on the ceiling). `last_load` and `vam_process` status say which phase a load is in; the done view adds `uidSettleS`; a launch forgets the previous VaM's load; a load the watchdog ended says so.
- `vam_process close` gives back a lease it took implicitly: it outlived the call and made the next session queue behind a lease that protected nothing.
- `vam_adapter_vpb_load_stats` attaches VPB's parentheticals (`(23.6%)`, `(last:47)`) to the field before them, reads a range as from/to, and names a missing `[VB] PERF` line.

### Security
- The release builds the VaM plugin on a GitHub-hosted runner, no longer on a self-hosted runner. It compiles against a published stand-in for VaM's, Unity's and
  BepInEx's assemblies (`bepinex/refs`: names, signatures and constants only, no VaM code) and is
  checked against every reference the build against VaM makes, and the stand-in against the one
  recorded from the build against VaM, before it is attested. It builds with the .NET SDK that build used, with
  which the two builds are byte-identical. Anyone with VaM can check a release DLL against their own install:
  `python scripts/build_plugin.py --verify VamMcpBridge.dll.buildinfo.json --vam-root <VaM>`
  (docs/RELEASING.md).
- An install or a sound import refuses VaM MCP's own private files as its source.
  It guarded where a copy landed and not where it came from, so installing `<VaM>/claude_mcp` with
  `into` copied the link token into `Custom`. Refused by where the path really leads, with the
  place named and nothing written; every other folder, the VaM folder's own `Custom` and `Saves`
  included, installs as before. A file holding a link token that is in use now is refused wherever
  it is (a `--client-config` file, `~/.claude.json`), read after decompression and inside a `.var`.
- A share that cannot be reached (`network: true`) is refused with the path named: Windows
  error 53 or 67 as not found, 64 as a bad request. On Python 3.11 error 64 escaped as an
  internal error.
- Plugin presets (`kind: plugin`, `scope: session`) and a `vam_core_storable_json` restore of a
  `PluginManager` load as asked, plugins with their settings; the reply lists the plugins the call
  added and removed. A first version refused them, which left no way to load a plugin preset with
  its settings. SECURITY.md lists every route that runs plugin code.
- Text may hold a web address: a string param, a plugin's text field and VaM's own text fields
  take one (a device server's `ws://127.0.0.1:12345`, a credit line), where a first version
  refused any string that looked like one. A url spot still refuses a web address, a bare host
  and a network share, and now takes a file on a local drive outside the install: a url param, a
  url param's own text box (written through the param, since VaM commits those only on Enter), a
  trigger action aimed at one, and the scene audio library's clips. Refusing a preset from outside the install says
  why (VaM refuses it too) and where to put the file.
- VaM's file dialog works anywhere in the install: `vam_core_ui_file` goto opens any folder in it
  (`Custom/Atom/Person/Appearance`, `Custom/Scripts`), and select or a confirming pick goes ahead
  outside `Saves/` when the file is named as `target`, so your client shows which file before it
  runs. A save there stays in `Saves/` or `Custom/`. A capture's reply also gives the file's
  absolute path.
- Installs ask instead of refusing: a `.var` a browser saved under another name installs as
  `Creator.Package.<version>.var` once you give its `version` (the reply names the package and
  asks); a file on a network share is read with `network: true` (`vam_core_install_package`
  only); a Hub package over the 2 GiB limit is refused with its declared size
  before anything downloads.
- An install that would overwrite a different file asks for `replace: true` instead of refusing;
  with it the old file is moved to `Saves/vam_mcp/replaced/<time>/` (never deleted, put back if
  the install fails), and the reply and install record say where. A link or folder in the way is
  still refused. A zip of loose presets (no `Custom/` or `Saves/` folders) installs with `into`, a
  folder under `Custom/` or `Saves/`.
- A web page has a route into VaM's browsers: `vam_core_browser`
  opens an `https://` (or `http://`) address, or a page on this computer (`file:///C:/...`), in a
  WebBrowser or WebPanel atom, as typing it in that browser's address bar does, and your client
  asks every time, with the address in the prompt. VaM's own web browser setting and site list
  still apply, checked on the site the address really names (VaM's own check reads only part of
  an address): a page VaM would block changes nothing, and the reply names the routes. Every
  other url spot still refuses a web address; `set_param`, `ui_set` and `storable_json` on a
  browser's address now name this tool.
- More refusals that now have a way through:
  - an approved plugin gets the 30-second slow tier it declares for a long job, instead of
    timing out at the ordinary deadline;
  - a plugin that once froze VaM is no longer stuck until a restart: its refusal says how long it
    blocked, and `vam_trust_plugin` action `clear_quarantine` (your client asks) clears it;
  - `vam_core_security_pref` turns one of VaM's own security settings on or off (plugins, their
    network access, the Hub and its downloader, the web browser, non-whitelisted domains), as your
    click in VaM's preferences does, and your client asks every time; accepting VaM's terms stays
    yours. The UI tools now also refuse VaM's private network-access toggle and its terms
    controls. The generic tools no longer refuse a plugin's own params whose names merely contain
    a security setting's name.
- More of what you ask for has a route:
  - `vam_core_overwrite_look` (two-call) replaces a saved look; the old preset and thumbnail are
    moved to `Saves/vam_mcp/replaced/<time>/`, not deleted. `vam_core_save` mode look still
    refuses an existing name, and now names it;
  - mount and wear take `enable: true` for a package the user disabled: it is enabled as VaM's
    own Enable does (the `.disabled` marker is removed, so it stays enabled), and the reply says
    so; without it the refusal names the argument;
  - `vam_process` close with `force: true` closes a VaM this session did not start (the user's
    own), only when no other session holds or queues for VaM, never under the user's hold, and
    only when one VaM is running; launch with `vr: true` starts it in VR;
  - a checkpoint you name is kept apart from the 20 automatic ones (up to 100), and a checkpoint
    reply lists every file it pruned;
  - replies say what they cut or dropped: pruned default screenshots, items cut at 200
    characters (`cutItems`), a page limit clamped to its maximum (`limitClamped`), and a motion
    another session stopped without putting the start pose back.
- Fewer refusals of what you asked for:
  - a two-call commit stays valid for 15 minutes (was 2), so a careful read of the client's
    prompt no longer expires it; a commit is still refused if atoms were added, removed or
    renamed since the preview (a param or pose change on atoms that stayed is not seen);
  - `vam_core_describe_atom` with no filter lists the atom's storables (paged) and says how to go
    deeper, instead of refusing;
  - package text (`vam_describe_package`, `vam_find_content`) keeps up to 8,192 characters, the
    index's own cap; any cut text is reported with `truncatedAt` and its full `length`;
  - the bridge-token write rule matches the exact param `bridgeToken`, so a param or
    atom whose name merely contains it is writable;
  - in VR, `vam_core_camera_vr` with `auto_reset: false` leaves the view where it put it; the
    plain camera tool still always puts it back;
  - when VaM's VR probe gives no answer, a VaM that `vam_process` launched in desktop mode is
    treated as desktop (the reply says so in `vrState`) rather than refused.
- `vam_core_audio_output` has a `mode` for every way VaM changes sound, and requires it: `param`,
  `action` ("Unmute"), `binding` (a plugin's "Volume Up"), `ui` and `click` (a sound control in a
  panel), `ramp` (fade a volume) and `trigger` (write a trigger aimed at sound). Each had no route before; the tools that refuse them now name the mode.
- Sound settings no longer sink a whole call: a pose or `vam_core_storable_json` restore that
  carries a mute or volume among other keys applies the rest and names what it left for
  `vam_core_audio_output`. `resetMissing` is refused only when the storable holds a sound
  setting (any storable, read first), and UI labels are matched by word, so a "Breast Volume"
  slider is no longer taken for sound.
- `vam_core_batch_read` scans each result as the tool that read it, so a batched log line is
  cleaned and capped like a direct one; the scan also flags a dict key holding hidden or
  instruction-like text (the key itself is unchanged).
- `vam_trust_list` shows a tool's flagged input-schema text, escaped, and says when its output
  schema was flagged, so an acknowledgement is never of text the person could not see.
- A leftover `VAM_MCP_*` variable that nothing reads (a typo, or a removed switch such as
  `VAM_MCP_BLOCK_AUDIO_OUTPUT`) is warned about once, by name and never by value, and `vam-mcp
  doctor` lists it as `unknown settings`, so nobody believes it still blocks anything.
- A path you give a tool cannot name VaM MCP's own `Saves/vam_mcp` folder, so a scene save cannot
  replace a checkpoint or plant an install record; the hub's own writes there are unchanged.
- A file to install or import is refused when it is on a mapped network drive or reached through a
  symlink or junction that leads to a network share, not only when it is spelled `\\server\...`.
- A package install no longer deletes a leftover `<name>.var.part` it did not create; its temp
  file has a name of its own, and a write that fails part way removes it.
- A path naming a folder with a trailing dot or space is refused (Windows strips them, so
  `Saves/vam_mcp./x` would land in `Saves/vam_mcp`), and so is a link whose target cannot be read.
- A caller error and an unexpected failure are scanned like every other refusal before your client
  sees them.

### Changed (for anyone who ran a pre-release build)
- A plugin approval no longer lapses on a version bump that keeps the plugin's declared tools. Approvals made under the old version-bound rule are carried over, without asking,
  the first time the hub sees that same version running; one whose version has already moved on
  is asked again.
- The licence is now the vam-mcp Licence 1.0 (`LicenseRef-vam-mcp-1.0`), not
  AGPL-3.0-or-later. Use it for anything, commercial work included; change it for yourself or
  your own organisation; share copies only unchanged and free of charge, and send changes to the author instead.
  `VamMcpTools.cs`, the helper plugin authors copy, stays MIT. VaM MCP is therefore
  source-available, not open source.
- Every error starts with the tool you called, a merged tool with its mode (`vam_core_watch (mode
  'until'): ...`); the plugin's own messages no longer name its internal ops.
- The plugin and the hub speak wire protocol 1: a `VamMcpBridge.dll` from before this release is
  refused at the link, with both protocols named; replace it with the one from this release.
- A third-party plugin must echo the `callId` on every result: one that does not, or that echoes
  another call's, is refused, and nothing of it reaches the agent. vam_health no longer reports
  `never_correlates`.
- Tools that did one job in pieces are one tool with a `mode`: `vam_core_watch`,
  `vam_core_set_mode`, `vam_core_ui_panel`, `vam_core_plugin`, `vam_core_wear`, `vam_core_capture`,
  `vam_core_save`, and the VPB tag tools `vam_adapter_vpb_tags` / `vam_adapter_vpb_tag_edit`. An old
  tool or argument name gets the ordinary refusal (`no published tool named ...`, or an unexpected
  argument), with nothing sent and no lease taken; there is no pointer to the new name.
- Until the first release the hub, proxy and plugin change together, so the code that kept
  earlier private versions working is gone, and each of these now refuses with its reason:
  - `vam_core_audio_output` without `mode` is refused (its `param` default is gone);
  - a name the hub does not publish is refused before the lease, so it never takes or queues for
    it; `vam_invoke` naming a tool your client gates, or itself, answers its refusal before the
    lease too (it used to say `lease_held` first), and checks its target's arguments against the
    schema first;
  - an attach with no session id and pid is refused with the reason, the proxy prints it and starts
    no daemon (it used to attach under a stand-in `hub:<principal>` identity), and a handshake
    with a token and no proof is refused (the plaintext-token path is gone);
  - a call that is still running when its session's last proxy leaves finishes with its own
    result and writes nothing to the lease, and no longer raises;
  - a human hold on the lease with no expiry counts as expired, as one with an unreadable expiry
    did; VaM is still not closed under it, and the reason says its expiry is missing or invalid;
  - a state file with no `fingerprint` is not attached to;
  - `vam_core_undo` no longer pings the plugin for undo guards before a revert; a reply without the
    guard echo still keeps the entry on the stack;
  - the hub no longer parses the bridge event kinds `provider_registered`, `provider_unregistered`
    and `disconnected`, which the bridge never sent;
  - a `config.toml` key that names a removed setting stops the hub like any unknown key, and
    `vam_health` no longer lists removed settings: `vam-mcp doctor` does, for variables;
  - `vam-mcp configure` and `uninstall` leave an MCP server entry you named `vam-mcp` alone; only
    the `vam` entry is theirs.
- `vam_core_camera`'s `fov` used to mean the field of view frame fitting ASSUMED (default 40); it now
  SETS the view's, and frame/view-set fit with it, or with the camera's current fov when it is
  omitted. A call that passed `fov: 40` now also sets the view to 40, VaM's default.
- Freezing the scene takes the lease like any other change.
- `vam_core_storable_json` restore checks nested values too (trigger actions, a plugin list):
  a restore of only nested keys used to report `applied: 0` even when VaM took every one. A
  nested key VaM did not keep at all is now `notApplied` (`complete: false`); one it stored
  differently (often a default VaM leaves out, since it saves only non-default values) is
  `notCompared` with the first mismatching path in `mismatches`, and `complete` stays true.
  Scalars compare as VaM stores them (`0.50` reads back `0.5`). The reply counts the keys it
  `restored`. A trigger action's `urlValue` is now a url spot like `stringValue`: a web
  address there is refused (it slipped past the guard before).
- `vam_core_capture` mode `zoom` shoots from the same canonical viewpoint as a screenshot and
  `vam_core_camera` place/get. While VaM's menu was open it used the live view, which VaM
  slides sideways; the reply now gives `hudOffsetMeters` and the live position `fromLive` (an
  `{x,y,z}` object like `from`), and the user's view still does not move.
- `vam_core_diagnose_scene` and `vam_core_repair_scene` say WHY a listed plugin runs no
  script: each row of `plugins` has a `reason` -- its file does not exist (usually a package
  that is not installed; VaM still keeps the entry) or it did not compile. They also report a
  plugin the scene file declares that has no entry now (`pluginsNotLoaded`: removed after load,
  or refused by VaM), which counts against `healthy` / `fixed`, as does a file atom they could
  not find (`pluginCheck.complete`). Persons VaM renamed on load are paired by order.
- The hub's per-run token file (`claude_mcp/bridge_info.json`) can no longer shadow a newer
  token. The plugin reads it before its BepInEx config, so one left by an earlier hub made VaM's
  every handshake fail. The hub now writes it whenever it knows the VaM install (named by
  `VAM_MCP_VAM_ROOT`, or found by self-provisioning), for a generated or a pinned token, with its
  pid, and removes it when it stops. A pinned token with no install named is written nowhere,
  but a stale file holding another token is removed (or, with self-provisioning off, named in
  the log). If the file cannot be written, a stale one is removed so the config wins, and with
  `VAM_MCP_VAM_ROOT` set the token falls back to the config as before.
- `vam_process` close with `force` takes `expect_pid` and `expect_started` (both from
  `status`): it then closes the running VaM only if it is that very process, checked under the
  lease lock, so a pid another VaM reused is never closed. The task eval uses it to close, at
  the end of a run, the VaM its VaM-closed task launched (it used to be left running).

### Removed
- Linux and macOS support. VaM MCP runs on Windows only, as VaM does: on another OS
  every entry point says so in one line and exits 2. The POSIX code paths are gone.
- The arm (`vam_arm`, `vam-mcp arm`, `VAM_MCP_REQUIRE_ARM`) and the operator switches for plugin
  audio, network and unsafe classes: the MCP client's permissions are the gate.
- The install rules that decided which packages could be installed (the paid-package
  classification, the per-package deny list and policy file, the scene-reference narrowing) and
  the two-call install. The Hub refuses to serve a paid package nobody bought, and VaM MCP says so.

[Unreleased]: https://github.com/holomancer/vam-mcp/commits/main
[1.2.0]: https://github.com/holomancer/vam-mcp/releases/tag/v1.2.0
[1.1.0]: https://github.com/holomancer/vam-mcp/releases/tag/v1.1.0
[1.0.1]: https://github.com/holomancer/vam-mcp/releases/tag/v1.0.1
[1.0.0]: https://github.com/holomancer/vam-mcp/releases/tag/v1.0.0
