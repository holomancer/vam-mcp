# The VaM lease -- file format v1

**Status:** the canonical spec (P6-09, ADR D-032). vam-mcp owns it; any other tool that drives the
same VaM reads and writes the SAME file and tests against the fixtures in `tests/fixtures/lease/`.

## Why it exists

Once several AI-app sessions share one hub (G-005 / D-031), holding an MCP connection costs nothing.
The scarce thing is the single running VaM: one scene, one camera, sometimes the user at the
controls. Without coordination one session can load a scene under another's batch, move the camera
another is capturing with, mutate atoms another is measuring, or close VaM in the middle of someone
else's work. Two independent entry points reach that VaM (the hub, and an earlier prototype
tool), so the lease is a FILE both honour rather than state inside either.

**This is cooperative coordination between cooperating sessions, not a security boundary.** Any
same-user process can write the file or claim any session id. It stops accidents between
well-behaved agents; the safety model (classes, arms, target-deny, the audio rule) is unchanged and
does not depend on it.

## Location and locking

- Lease file: `<VAM_ROOT>/claude_coord/vam_lease.json`.
- Mutex: a sibling `vam_lease.json.lock`, created with `O_CREAT | O_EXCL`. Retry every **50 ms** for
  up to **5 s**. A lock file older than **10 s** is stale and may be deleted, then retried.
- Every write: write `vam_lease.json.tmp`, then `os.replace` onto `vam_lease.json`, while holding the
  mutex. Remove the lock file when done (in a `finally`).
- A missing lease file means FREE, generation 0. An unparseable one is treated as FREE and is
  overwritten by the next writer (a corrupt file must not wedge every session forever).

## Reading (G-045, D-064)

A read has three outcomes, and an implementation must keep them apart:

- **No file:** FREE, as above, but only once no replace can be in flight. On Windows, under load,
  a read can find NO file while a writer's rename is blocked (measured 2026-12-16: gaps up to
  81 ms, with `vam_lease.json.tmp` still there). So a read that finds no file looks at
  `vam_lease.json.tmp` first, then at `vam_lease.json` again. If the file is there by now, or the
  `.tmp` was last written less than **3 s** ago (a writer's replace window plus a second), it
  retries as for an unreadable file (below), and is unreadable, never FREE, if that lasts its
  whole window. Otherwise (no `.tmp`, or an older, left-over one) it reads once more at once, and a
  second miss in a row is FREE.
- **Unparseable** (the bytes are not UTF-8 JSON, or not an object): FREE, overwritten by the next
  writer, as above.
- **Unreadable** (the file is there but the read itself fails): NOT free. On Windows a read that
  meets a writer's `os.replace` fails with a sharing violation / access denied (`PermissionError`)
  for a few milliseconds (measured: every window under 9 ms; `scripts/g045_lease_read_race.py`),
  and so does any read while another process holds the file without read sharing. Retry such a
  read every **10 ms** for up to **1 s**; any other read error, or a permission error on another
  OS, is unreadable at once. The retry blocks the reading thread: a server that serves several
  clients on one event loop makes the read in a worker thread.
- **A write is never built on a read that failed.** A read-modify-write whose read is still
  unreadable after the retry refuses (retriably) and leaves the file as it was; writing
  `empty_doc()` plus its own change would wipe the holder, the queue, `vam` and `lastRun`.
- **A reader that cannot read says so.** It reports the lease as unreadable (or refuses,
  retriably), never as FREE. vam-mcp's answer for each of its readers is in D-064.

## Schema v1

```json
{
  "version": 1,
  "generation": 7,
  "holder": {
    "session": "claude:12345",
    "pid": 12345,
    "kind": "agent",
    "label": "pose batch",
    "via": "vam-mcp",
    "acquired_utc": "2026-10-08T21:00:00Z",
    "heartbeat_utc": "2026-10-08T21:04:10Z"
  },
  "queue": [
    {"session": "claude:777", "pid": 777, "label": "...", "via": "vamctl",
     "since_utc": "2026-10-08T21:03:00Z"}
  ],
  "vam": {"pid": 4242, "launched_by": "claude:12345"},
  "last_generation": {"claude:12345": 7, "claude:777": 5}
}
```

| Field | Meaning |
|---|---|
| `version` | `1`. A reader that sees a HIGHER version must not write the file (it would drop fields it does not know). |
| `generation` | Incremented by 1 every time the holder SESSION changes. Re-acquiring your own lease does not bump it. |
| `holder` | `null` when nobody holds it. `kind` is `"agent"` or `"human"`; `via` is `"vam-mcp"` or `"vamctl"` (the earlier prototype tool). A human holder also carries `expires_utc`. OPTIONAL: `hold_id`, a random id vam-mcp gives each acquisition (D-096), so a release can tell it from a later hold of the same session; other writers may omit it, and readers must preserve it. |
| `queue` | FIFO of sessions waiting. Each entry is unique by `session`. OPTIONAL in an entry: `started`, the queued process's creation time (Windows FILETIME ticks, as `vam.started`), written when it can be read; and `hold_id`, as in `holder`. |
| `vam` | The VaM process the launch commands started, and who started it. Written only by `vam-mcp vam launch\|close` and the hub's `vam_process` tool (the same functions, D-040). OPTIONAL (G-019): `launcher_pid` + `launcher_started` (the launcher's claude process and its creation time), written only when the identity IS `claude:<launcher_pid>`; and `conversation`, the launcher's Claude conversation id, written only with them. Since 2026-11-20 also `log` (the launch's `-logFile`, for `keepLogs`; re-checked as a `.log` under the VaM root before it is copied) and `monitor` (the launch monitor's limits in GiB, its `progress` -- the summary peaks and when they were saved, every 10 readings -- and a `stopFailed` when a watchdog stop did not take), so a restarted hub resumes it and says it `resumed`, with the gap when known. |
| `lastRun` | OPTIONAL (2026-11-20). What the last run left: written at a close, a watchdog stop, or a monitored VaM exiting on its own -- `closedUtc`, `pid`, `launchedBy`, `vamWasRunning`, and when present `logs` (the kept-logs folder and what was copied, missing or failed), `monitor` (the run's summary: `peakPrivateBytes`, `peakWorkingSetBytes`, `peakCommitBytes` as sampled; `osPeakPrivateBytes`, `osPeakWorkingSetBytes`, `osCommitPeakBytes` as the OS kept them; `minAvailableBytes`), `stoppedBy`/`reason`/`atBytes`/`afterS`, `exited`. A forced close records the process it closed: its launcher and monitor only when the record WAS that process. A close made without the monitor (the CLI) gets the monitor's figures added when the monitor ends. Read by `vam_process` status; the next launch REMOVES it. |
| `last_generation` | OPTIONAL. Session -> the `generation` at which it last acquired. Lets a stateless caller (each call of a command-line tool is a fresh process) tell whether someone else used VaM since. Readers that do not know it must preserve it when writing back; readers must tolerate its absence. |

Timestamps are UTC ISO-8601 with a `Z` suffix.

## Session identity

A session is `claude:<pid>`, where `<pid>` is the nearest ancestor process named `claude.exe` (or
`claude` on POSIX) of the process doing the acquiring. The hub's proxy is spawned directly by it;
a command-line tool is a few hops below it; both compute the same id with no configuration. The environment
variable `VAM_LEASE_SESSION` overrides it (used verbatim). The hub's proxy computes it and sends it
in the attach handshake; the daemon keys the lease on it. The daemon refuses an attach, with its
reason, unless the hello's `session` is a non-empty string other than `human` (the id of the user's
own hold) and its `session_pid` an integer from 1 to 2^32 - 1 (a Windows process id is 32 bits; a
lease file holding a wider pid counts that holder as gone). A call still running after its session's last
connection closed acts as no session: it takes nothing and writes nothing.

## Rules

**Valid holder.** `kind == "human"` until its `expires_utc` (one whose `expires_utc` is missing,
null or unreadable, or further than 24 hours after `acquired_utc`, counts as already expired: only
a damaged or hand-edited file has one), OR (`pid` is alive AND `heartbeat_utc` is
younger than **TTL = 600 s**). Anything else is FREE: a crashed or forgotten session cannot block
anyone.

**Acquire** (under the mutex):
1. If you already hold it: refresh `heartbeat_utc`. Done.
2. Prune the queue of entries whose `pid` is dead. An entry with `started` is ALSO gone when its
   pid now runs a process created at another time, or one whose time cannot be read (it was
   readable when it queued, so the pid belongs to another process: a SYSTEM or elevated process
   reusing it read as alive and blocked the queue for good). An entry without `started` whose pid
   cannot be opened is believed only for TTL after `since_utc`. Holders are unchanged: a pid that
   cannot be opened stays alive, and the heartbeat TTL bounds it.
3. If the lease is FREE and (the queue is empty OR you are at its head): take it.
   - Let `prev = last_generation.get(you)` (absent field = `{}`).
   - If `prev == generation`, nobody has taken it since you did: no bump, and
     `generations_since_you_last_held = 0`.
   - Otherwise `generation += 1`, and `generations_since_you_last_held = generation - 1 - prev`
     (or `null` if you never held it). Example: you took it at 5, others at 6 and 7; you take it
     now, it becomes 8, and 2 generations passed.
   - Set `last_generation[you] = generation`, remove yourself from the queue.
   - If `generations_since_you_last_held > 0`: **VaM was used by someone else -- reload your scene
     and re-verify before trusting anything** (also the P3-30 stale-uid invalidation signal).

   So "the holder session changed" is defined by `last_generation`, not by `holder`: after a
   release `holder` is `null`, and only `last_generation` remembers who took it last. Writers MUST
   maintain the field; readers MUST tolerate its absence.
4. Otherwise: append yourself to the queue if absent, and report the holder, your queue position,
   and the generation. **Never take a valid lease from someone else.**

**Heartbeat.** The holder refreshes `heartbeat_utc` on EVERY op it sends -- reads included -- so a
long measurement phase does not lose the lease.

**What needs the lease.** Anything that mutates the scene, loads, moves the camera, or launches or
closes VaM. Read-only ops never need it. An op whose class is unknown counts as mutating (fail
closed). Freezing the scene is a write like any other and takes the lease (D-051: it is a creator's
tool, not a safety stop). Only a motion driver STOP is never gated.

**Release.** Clear `holder` (leave `generation` alone). A session releases explicitly, and the hub
auto-releases when the last proxy carrying that session id disconnects (this also drops a lease
the same session took through another tool: the session ended). A `vam-mcp call` (or `plugin
call`) connection is not such a proxy, and does not count when the hub asks whether the last proxy
left: its attach hello says `"one_shot": true`. Its disconnect releases only the one acquisition
that connection made itself (a free lease it took, or the queue entry it made, named by its
`hold_id`), and only while that same hold is still in the file and no proxy of its session is
connected, checked and released under the lock. A call never ends a lease it did not take: not one
its session holds by another route, and not one its session released and took again, or that
lapsed and was taken again, after the call took it (D-096). Known limit: a call that took the
lease and reattaches to the next hub after a hub restart (G-022) owes nothing there, so that lease
lapses on its heartbeat TTL instead.

**Human.** A `kind: "human"` holder means the user is driving VaM by hand; agents queue behind it.
It is set and cleared at the user's request: a command they run (`vam-mcp lease human on|off`) or
the `vam_lease_human` tool, which every MCP client asks them about and `vam_invoke` refuses (since
2026-11-15 the client's prompt is the human gate). It carries `expires_utc`, 4 hours after it was
set unless asked otherwise (at least a minute, at most 24 hours), so a forgotten one cannot block
everyone for ever. A lapsed human hold is REPORTED, not silently free: status shows `human_lapsed`
(its label, and its expiry as written, or null) until another holder replaces it, and nothing
closes VaM while it is there, because the user may still be at the controls. Taking a human hold from an agent fires that
agent's release hook, so its motion driver stops. The label (agent-written when the tool sets it)
is one plain line of at most 80 characters.
Turning it on PREEMPTS an agent holder (the user at the controls outranks any
agent) and bumps `generation`, so that agent is told on its next acquire that someone else used VaM.
It uses the session id `"human"` and pid `0`.

**Closing VaM.** Only the launch/stop commands close VaM, by `vam.pid`, and only when there is no
valid holder and the queue is empty (`close_if_idle`). The hub never launches or closes VaM. Since
P7-09 those commands are `vam-mcp vam launch|close|status` (`src/vam_mcp/vam_process.py`): launch
refuses a second instance or another session's hold or queue and records
`vam.{pid, launched_by, started}` (`started` = the process creation time, so a reused pid -- even by
another VaM -- is never mistaken for ours); close acts only on that exact process, verifies the kill
took effect, and clears the record. **Both bump `generation`**: VaM restarting under everyone is
someone else using VaM, and a session that held it before must be told on its next acquire. A
launch from a `proc:` identity is refused (no later close could match it); to recover a record whose
launcher is gone, stop that VaM by hand -- the next `launch` overwrites a record when no VaM runs.

**The same conversation in a new process (G-019).** A Claude client can replace a session's claude
process mid-conversation, which changes its `claude:<pid>`. A launch from a `claude:<pid>` identity
records `vam.launcher_pid` + `vam.launcher_started`, and, when the launcher's environment has
`CLAUDE_CODE_SESSION_ID` (1-128 of `[0-9A-Za-z._-]`, starting alphanumeric), `vam.conversation`.
- A close from the SAME identity is refused when `launcher_started` is recorded and that pid's
  creation time now differs: the launcher exited and an unrelated process was given its pid.
- A close from a DIFFERENT identity is accepted only when the caller is a `claude:` identity, the
  record names a launcher, the caller's conversation equals `vam.conversation`, and the recorded
  launcher is gone (not alive, or its pid now another process). A launcher still running in the
  same conversation is refused with its pid. Every other close rule still applies, and the reply
  names the identity taken over (`adopted_from`).
- Every refusal says which condition failed. A different or absent conversation, or an old record
  without the fields, is refused as before.
- The proxy's attach hello carries `conversation` (only when it has one) next to `session` and
  `session_pid`; the hub drops a malformed one. (The conversation id is not the lease identity: measured on
Claude Code 2.1.325, `--resume` keeps it in an MCP server's environment but `--continue` hands the
server a fresh one, so a proxy and a CLI could disagree.)

## Fixtures

`tests/fixtures/lease/` holds one canonical file per state: `free.json`, `held-valid.json`,
`held-stale.json`, `human.json`, `queued.json`, and `launched-conversation.json` (a free lease
whose `vam` record carries the G-019 launcher fields). Three placeholders make the time-dependent ones valid
at any date: the timestamp `"NOW"` (substitute the current UTC time), `"NOW+4H"` in a human holder's
`expires_utc` (four hours after it), and, in an AGENT holder or a queue entry, pid `0` (substitute a
pid that is alive -- the test's own). Everything else is literal: `held-stale.json`'s heartbeat is in
2000, `human.json`'s too (a human hold ignores it), and a human holder's pid `0` is real (it is
never checked).
A reader passes the conformance check when it classifies each fixture as its name says, and a
writer when acquiring against `queued.json` as a third session queues it at position 2.
