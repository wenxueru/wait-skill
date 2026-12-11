# `waitd`: service operations

[简体中文](waitd.zh-CN.md)

`waitctl` sends commands to the local `waitd`. The daemon runs watchers, enforces deadlines, manages locks and logs, and delivers events. It also runs Goal and Loop commands one at a time per mode, with a 30-second limit per command. The agent decides what to check and whether the result meets the task's requirements.

## Service lifecycle

`start`, `goal`, and `loop` start the service when needed. Use these commands to manage the service and inspect individual watches.

```bash
python /path/to/wait/src/waitctl.py daemon start
python /path/to/wait/src/waitctl.py daemon status
python /path/to/wait/src/waitctl.py list
python /path/to/wait/src/waitctl.py show WATCH_ID
python /path/to/wait/src/waitctl.py cancel WATCH_ID
python /path/to/wait/src/waitctl.py daemon stop
```

The Unix socket is `/tmp/wait-skill-<uid>/waitd.sock`. Its directory uses mode `0700` and the registry uses `0600`.

`show` and `list` can read an older daemon after an upgrade if the protocol version still matches. Starting or editing tasks also requires matching source. Let active watches finish before stopping the old daemon to switch versions.

The registry keeps active watches, Loop timers awaiting acknowledgement, and the latest 256 other terminal records.

## Watcher submission

```text
waitctl.py start -- <watcher options> -- <waiting program and arguments>
```

Before reporting success, `waitctl` checks that the record is readable, the waiting program started, and any active watcher holds its lock. The response also includes the delivery status and deadline. If startup cannot be verified within five seconds, `waitctl` cancels the watch. A short-lived program may finish before the response arrives. If the program fails to start, the daemon saves a failure record and diagnostic log and releases the lock. See the [Wait workflow](wait.md#workflow) for a complete example.

| Response field | Meaning |
| --- | --- |
| `watch_id`, `log_file`, `lock_file` | Watch ID and paths to the log and lock. Generated for standalone waits unless provided. |
| `watcher` | Current watch status |
| `query: verified` | The waiting program started |
| `delivery` | Whether the session can receive events. [Client delivery](clients.md) |
| `session`, `deadline` | Session to notify and the program's deadline |

Relative state, log, and lock paths are resolved from the working directory used to submit the watch. Wait passes the arguments after the second `--` directly to the program without invoking a shell. A timeout or cancellation stops the whole process group. Move status checks that used `--ready` or `--terminal` into the [waiting program](wait.md#waiting-program-contract).

## Persistence and recovery

Wait writes the result log before the registry. A watcher failure can reference the existing log through `durable_result`. See the [result contract](wait.md#results) for event fields and output limits.

After a restart, active watches pick up from their last saved phase. Their records show `recovered_at` and `recovery_action`.

| Saved state | Recovery |
| --- | --- |
| Program never started | Start it within the original deadline. |
| Program had started and its result log matches this watch | Use the saved result to finish the watch or deliver its original event. |
| Program had started but no result was saved | Record `interrupted` for review. |
| Event pending, busy, or offline | Continue delivery from the saved result and retry time. |
| Delivery was `attempting` | Record `unconfirmed`. Check the original conversation before another wake. |
| Delivery already accepted | Finish the watch or wait for the Goal acknowledgement. |
| Loop saved its next run but the timer is missing | Restore the timer with its saved watch ID. |

Finished watches release their locks. If Goal `check` reports `orphaned_wait`, recover the [original node](goal.md#recovery).

## Watcher failures

A saved `watcher_failed` result follows the usual delivery process. If Wait cannot save a delivery attempt, it logs the storage error and keeps the result in memory. A running Claude Code `follow` can still read it. Wait saves the attempt before sending an external notification. [Client delivery](clients.md)

Use `show SHORT_ID` and the original conversation to inspect the result and any delivery evidence. Then follow the [resume steps](../SKILL.md#resume-messages).
