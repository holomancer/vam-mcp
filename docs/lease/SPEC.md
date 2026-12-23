# The VaM lease: file format v1

This page specifies the lease file. Any program that drives the same VaM reads and writes this file by
these rules, and tests itself against the fixtures in `tests/fixtures/lease/`.

## Why it exists

Several AI sessions can share one VaM through one hub. The connection costs nothing; the scarce thing is
the running VaM, with one scene, one camera and sometimes the user at the controls. Without coordination
one session can load a scene in the middle of another's batch, move a camera that another is capturing
with, change atoms that another is measuring, or close VaM during someone else's work. The hub is not the
only program that can drive VaM, so the lease is a file that all of them can honour, and not a state
inside the hub.

**The lease is cooperation, not a security boundary.** Any program of the same user can write the file or
claim any session id. It prevents accidents between well-behaved sessions. The safety model in
[SECURITY.md](../../SECURITY.md) does not depend on it.

## Location and locking

- The lease file is `<VAM_ROOT>/claude_coord/vam_lease.json`.
- The mutex is a sibling file, `vam_lease.json.lock`, created with `O_CREAT | O_EXCL`. Retry every
  **50 ms** for up to **5 s**. A lock file older than **10 s** is stale: delete it and retry.
- To write, hold the mutex, write `vam_lease.json.tmp`, then `os.replace` it onto `vam_lease.json`. If a
  reader blocks the replace, keep trying for up to **2 s** (the replace window). Always remove the lock
  file when done (in a `finally`).
- No lease file means FREE, generation 0. A file that cannot be parsed counts as FREE too, and the next
  writer overwrites it, so a corrupt file cannot block every session for good.

## Reading

A read has three outcomes. Keep them apart.

- **No file: FREE**, but only once no replace can be in flight. On Windows, under load, a read can find
  no file while a writer's rename is blocked (gaps of up to 82 ms were measured, with
  `vam_lease.json.tmp` still there). So a read that finds no file looks at `vam_lease.json.tmp`, then at
  `vam_lease.json` again.
  - If the lease file is there by now, or the `.tmp` was written less than **3 s** ago (the replace
    window plus a second), retry as for an unreadable file (below). If that lasts the whole window, the
    lease is unreadable, never FREE.
  - Otherwise (no `.tmp`, or an old one left over) read once more at once. A second miss in a row is FREE.
- **Unparseable: FREE.** The bytes are not UTF-8 JSON, or not a JSON object. The next writer overwrites
  the file.
- **Unreadable: NOT free.** The file is there but the read fails. On Windows a read that meets a writer's
  `os.replace` fails with a sharing violation or access denied (`PermissionError`) for a few milliseconds
  (every measured window was under 9 ms; `scripts/lease_read_race.py` measures it), and so does a read
  while another process holds the file without read sharing. Retry a `PermissionError` every **10 ms** for
  up to **1 s**. Any other read error is unreadable at once. The retry blocks the reading thread, so a
  server that serves several clients on one event loop reads in a worker thread.

Two rules follow:

- **Never build a write on a read that failed.** If the read is still unreadable after the retry, refuse
  the operation as retriable and leave the file as it was. Writing an empty document plus your own change
  would wipe the holder, the queue, `vam` and `lastRun`.
- **A reader that cannot read says so.** Report the lease as unreadable, or refuse as retriable. Never
  report it as FREE.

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
    {"session": "claude:777", "pid": 777, "label": "...", "via": "other-tool",
     "since_utc": "2026-10-08T21:03:00Z"}
  ],
  "vam": {"pid": 4242, "launched_by": "claude:12345"},
  "last_generation": {"claude:12345": 7, "claude:777": 5}
}
```

Timestamps are UTC, ISO 8601, with a `Z` suffix. Readers must accept the absence of an optional field, and
writers must preserve every field they do not know.

| Field | Meaning |
|---|---|
| `version` | `1`. A program that sees a HIGHER version must not write the file: it would drop fields it does not know. |
| `generation` | Goes up by 1 each time the holder SESSION changes, each time the user's hold is turned on (even when it is on already), and each time VaM is launched or stopped. Acquiring your own lease again does not change it. |
| `holder` | `null` when nobody holds the lease. |
| `queue` | The sessions that wait, first come first served. Each `session` appears once. |
| `vam` | The VaM process that a launch started. See [The `vam` record](#the-vam-record). |
| `lastRun` | Optional. What the last run left. See [The `lastRun` record](#the-lastrun-record). |
| `last_generation` | Optional to read, required to write. Session -> the `generation` at which it last acquired. It lets a caller with no memory (each run of a command-line tool is a new process) tell whether someone else used VaM since. |

### A holder and a queue entry

| Field | In | Meaning |
|---|---|---|
| `session` | both | The session id. See [Session identity](#session-identity). |
| `pid` | both | The session's process id; `0` for the user's own hold. |
| `label` | both | What the session is doing, in plain words. |
| `via` | both | The name of the program that wrote the entry, such as `vam-mcp`. Information for people: no rule depends on it. |
| `kind` | holder | `"agent"` or `"human"`. |
| `acquired_utc`, `heartbeat_utc` | holder | When it was taken, and last refreshed. |
| `expires_utc` | human holder | When the user's hold ends. |
| `since_utc` | queue entry | When it joined the queue. |
| `started` | queue entry, optional | The queued process's creation time (Windows FILETIME ticks), written when it can be read. |
| `hold_id` | both, optional | A random id for each acquisition by an agent, so that a release can tell it from a later hold by the same session. |

### The `vam` record

Written only by `vam-mcp vam launch|close` and the hub's `vam_process` tool, which run the same code, and
by the hub's memory monitor.

| Field | Meaning |
|---|---|
| `pid`, `launched_by` | VaM's process id, and the session that launched it. Both are `null` when no VaM is recorded. |
| `started` | The process's creation time (FILETIME ticks), so that a reused pid is never mistaken for this VaM, not even when another VaM has it. |
| `vrmode` | The `-vrmode` it was started with: `None` or `OpenVR`. |
| `log` | The launch's `-logFile`, for `keepLogs`. It is checked again before a copy: a `.log` file under the VaM root. |
| `launcher_pid`, `launcher_started` | Optional. The launcher's claude process and its creation time. Written only when the identity is `claude:<launcher_pid>`. |
| `conversation` | Optional. The launcher's Claude conversation id. Written only together with the two above. |
| `monitor` | Optional. The memory monitor's limits in GiB; its `progress` (the peaks so far and the time they were saved, every 10 readings); and `stopFailed` when a watchdog stop did not take effect. A restarted hub resumes the monitor from this, and says that it `resumed`, with the length of the gap when known. |
| `benchmark`, `prefsSha256`, `prefsReason` | Optional, for a benchmark launch. The benchmark's name, and the hash of VaM's `prefs.json` at launch or the reason there is none. |

### The `lastRun` record

Written when VaM is closed, when the watchdog stops it, or when a monitored VaM exits on its own.
`vam_process` status reads it. The next launch REMOVES it.

| Field | Meaning |
|---|---|
| `closedUtc`, `pid`, `launchedBy` | When it ended, which process, and who launched it. |
| `vamWasRunning` | Whether VaM still ran when it was closed. |
| `logs` | When logs were kept: the folder, and what was copied, missing or failed. |
| `monitor` | The run's summary: `peakPrivateBytes`, `peakWorkingSetBytes` and `peakCommitBytes` as sampled; `osPeakPrivateBytes`, `osPeakWorkingSetBytes` and `osCommitPeakBytes` as Windows kept them; `minAvailableBytes`. |
| `stoppedBy`, `reason`, `atBytes`, `afterS` | For a watchdog stop: who, which limit, the value that passed it, and how long after the launch. |
| `exited` | VaM ended by itself. |
| `benchmark` | For a benchmark launch: its result, `stoppedHow` (`killed` or `exited`), and whether `prefs.json` changed (`prefsChangedAtClose`). |

A forced close describes the process it closed, so it carries a launcher and a monitor summary only when
the `vam` record WAS that process. When another program closes VaM without the monitor's figures (the
command line does), the monitor adds them when it ends.

## Session identity

A session is `claude:<pid>`, where `<pid>` is the nearest ancestor process named `claude.exe` (or
`claude`) of the process that acquires. The hub's proxy is a direct child of it, a command-line tool sits a
few levels below, and both compute the same id without configuration. With no such ancestor the session is
`proc:<pid>`, the acquiring process itself. The environment variable `VAM_LEASE_SESSION` overrides both and
is used as it is.

The proxy computes the id and sends it to the hub when it attaches; the hub keys the lease on it. The hub
refuses an attach, with its reason, unless `session` is a non-empty string other than `human` (the id of
the user's own hold) and `session_pid` is an integer from 1 to 2^32 - 1. A Windows process id is 32 bits,
and a holder in the file with a wider pid counts as gone.

A call that is still running after its session's last connection closed acts as no session: it takes
nothing and writes nothing.

## Rules

### Valid holder

A holder is valid when either is true:

- `kind` is `"human"` and `expires_utc` has not passed. A human hold whose `expires_utc` is missing, null,
  unreadable, or more than 24 hours after `acquired_utc` counts as already expired; only a damaged or
  hand-edited file has one.
- `pid` is alive AND `heartbeat_utc` is younger than **TTL = 600 s**.

Anything else is FREE, so a crashed or forgotten session cannot block anyone.

### Acquire

Under the mutex:

1. If you hold it already, refresh `heartbeat_utc`. Done.
2. Remove the queue entries whose process is gone:
   - its `pid` is dead; or
   - the entry has `started`, and the pid now runs a process created at another time, or one whose
     creation time cannot be read. The time was readable when the entry was made, so the pid now belongs
     to another process, such as a system process, that would otherwise block the queue for good; or
   - the entry has no `started`, its pid cannot be opened, and `since_utc` is older than TTL.

   This is for the queue only. A holder whose pid cannot be opened counts as alive, and the heartbeat TTL
   limits it.
3. If the lease is FREE, and the queue is empty or you are at its head, take it:
   - Let `prev = last_generation[you]` (a missing field is `{}`).
   - If `prev == generation`, nobody has taken it since you did: leave `generation` alone, and
     `generations_since_you_last_held = 0`.
   - Otherwise `generation += 1`, and `generations_since_you_last_held = generation - 1 - prev`, or
     `null` if you never held it. Example: you took it at 5 and others at 6 and 7. You take it now, it
     becomes 8, and 2 generations have passed.
   - Set `last_generation[you] = generation`, and remove yourself from the queue.
   - If `generations_since_you_last_held > 0`, **someone else has used VaM: reload your scene and check it
     before you trust anything**, uids included.
4. Otherwise add yourself to the queue if you are not in it, and report the holder, your position in the
   queue and the generation. **Never take a valid lease from someone else.**

"The holder session changed" is defined by `last_generation`, not by `holder`: after a release `holder` is
`null`, and only `last_generation` says who took it last. Writers MUST maintain it. Readers MUST tolerate
its absence.

### Heartbeat

The holder refreshes `heartbeat_utc` on EVERY operation it sends, reads included, so a long series of
measurements does not lose the lease.

### What needs the lease

Anything that changes VaM: the scene, a load, the camera, what is on screen, or launching and closing VaM.
Reads never need it. An operation of unknown class counts as a change. Freezing the scene is a change like
any other. One thing is never held back: STOPPING a motion or a frame sequence, so that any session can
stop a body that is being moved.

### Release

Clear `holder` and leave `generation` alone. A session releases explicitly, and the hub releases for it
when the last proxy with that session id disconnects. That also ends a lease the same session took through
another program: the session is over.

A one-shot connection (`vam-mcp call`, or a plugin command that uses it) is not such a proxy, and does not
count when the hub asks whether the last proxy has left. Its attach message says `"one_shot": true`.

- Its disconnect releases only the one acquisition that this connection made itself: a free lease it took,
  or the queue entry it added, named by its `hold_id`.
- It does so only while that same hold is still in the file and no proxy of its session is connected. The
  check and the release happen under the lock.
- It therefore never ends a lease that its session holds by another route, nor one that its session
  released, or let lapse, and took again after the call.
- Limit: a call that took the lease and then attached to a new hub, because the hub restarted, releases
  nothing there. That lease ends by its heartbeat TTL.

### The user's hold

A holder with `kind: "human"` means that the user is driving VaM by hand. Agents queue behind it. Its
`session` is `"human"` and its `pid` is `0`.

- **Who sets it.** The user, with `vam-mcp lease human on|off`, or an agent at the user's request with the
  `vam_lease_human` tool. That tool is one of those a client is meant to ask about by name, and `vam_invoke`
  refuses to run it.
- **It outranks agents.** Turning it on takes the lease from an agent that holds it and bumps
  `generation`, so that agent is told on its next acquire that someone else used VaM. The agent's release
  hook runs, which stops its motion driver.
- **It ends by itself.** `expires_utc` is 4 hours after it was set unless asked otherwise, at least a
  minute and at most 24 hours, so a forgotten hold cannot block everyone.
- **A lapsed hold is reported, not silently free.** Status shows `human_lapsed` (its label, and its expiry
  as written or `null`) until another holder replaces it. Nothing launches or closes VaM while it is
  there, because the user may still be at the controls.
- **Its label** is one plain line of at most 80 characters.

### Launching and closing VaM

`vam-mcp vam launch|close|status` and the hub's `vam_process` tool do this, with the same code
(`src/vam_mcp/vam_process.py`). **A launch and a close both bump `generation`**: a VaM that restarted is a
VaM that someone else used, and a session that held it before must be told on its next acquire.

**Launch** records `vam`. It is refused:

- while any VaM runs: there is never a second one;
- while another session holds the lease, or the user's hold is on or has lapsed;
- while another session is queued, unless the launching session holds the lease;
- from a `proc:` identity, because no later close could match it.

With no VaM running, a launch replaces whatever `vam` holds. So a record whose launcher is gone is recovered
by ending that VaM, by hand or with a forced close, and launching again.

**Close** ends the process that `vam` records, and only when this session launched it, no other session
holds the lease or is queued, and no user's hold is on or has lapsed. It checks that the process really
ended and then clears the record. If the recorded process is gone, or its pid belongs to another
process, nothing is ended and only the record is cleared.

**A forced close** (`force: true`) also closes a VaM that this session did not launch: the user's own, or
one that another session left. The same lease rules apply, and exactly one VaM must be running. With an
expected pid and start time it closes that process only.

**The watchdog** (the memory monitor of a launch) stops the VaM it was started for when a limit is passed,
clears the record and bumps `generation`. It never does so while a user's hold is in the file, on or
lapsed.

### The same conversation in a new process

A Claude client can replace a session's claude process during a conversation, which changes its
`claude:<pid>`. A launch from a `claude:<pid>` identity therefore records `launcher_pid` and
`launcher_started`, and also `conversation` when the launcher's environment has `CLAUDE_CODE_SESSION_ID`
(1 to 128 characters of `[0-9A-Za-z._-]`, starting with a letter or a digit).

- A close from the SAME identity is refused when `launcher_started` is recorded and that pid's creation
  time now differs: the launcher exited, and another process was given its pid.
- A close from a DIFFERENT identity is accepted only when the caller is a `claude:` identity, the record
  names a launcher, the caller's conversation equals `conversation`, and the recorded launcher is gone
  (not alive, or its pid is now another process). A launcher that still runs in the same conversation is
  refused, with its pid. Every other close rule still applies, and the reply names the identity that was
  taken over (`adopted_from`).
- Every refusal says which condition failed. A different or missing conversation is refused, and so is a
  record without the launcher fields.
- The proxy's attach message carries `conversation`, when it has one, next to `session` and `session_pid`.
  The hub drops a malformed one.

The conversation id is not the lease identity, because it does not reach every process alike. In Claude
Code, `--resume` keeps it in an MCP server's environment, but `--continue` gives the server a new one, so a
proxy and a command-line tool could disagree.

## Fixtures

`tests/fixtures/lease/` holds one canonical file per state: `free.json`, `held-valid.json`,
`held-stale.json`, `human.json`, `queued.json`, and `launched-conversation.json` (a free lease whose `vam`
record has the launcher fields).

Three placeholders keep the time-dependent ones valid at any date:

- the timestamp `"NOW"`: put in the current UTC time;
- `"NOW+4H"`, in a human holder's `expires_utc`: four hours after it;
- pid `0` in an AGENT holder or a queue entry: put in a pid that is alive, such as the test's own.

Everything else is literal. The heartbeat in `held-stale.json` is in the year 2000, and so is the one in
`human.json`, which a human hold ignores. A human holder's pid `0` is real, and is never checked.

A reader conforms when it classifies each fixture as its name says. A writer conforms when acquiring
against `queued.json` as a third session queues it at position 2.
