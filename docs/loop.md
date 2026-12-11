# `$wait loop`: repeat a task on a timer

English | [简体中文](loop.zh-CN.md)

Use `$wait loop <interval>: <task>` to run a task at regular intervals, or `/wait loop` in slash-command clients. The main agent runs the first iteration right away. Wait handles the timer between runs and allows only one iteration at a time. To check or stop a saved loop, use `status <state-file>` or `cancel <state-file>`.

## Lifecycle

```mermaid
flowchart LR
    start((invoke)) --> running[run iteration]
    running -->|complete + more runs| waiting[wait owns timer]
    waiting -->|timer returns Ready + begin| running
    running -->|count or duration reached| completed((completed))
    waiting -->|duration expired| completed
    running -->|cancel| cancelled((cancelled))
    waiting -->|cancel| cancelled
```

A successful `complete` either finishes the loop or schedules the next timer with one `watch_id`. Before running the next iteration, record that timer event with `begin` so a duplicate wake-up cannot run the task again.

The user may be away when the timer fires. For reversible choices, use reasonable defaults within the saved task and its authorization so the iteration can run unattended.

## Running example

This example checks the current branch's CI every ten minutes, up to four times in one hour.

```bash
python /path/to/wait/src/waitctl.py loop -- init \
  --label "Check CI on this branch" \
  --task "Check CI. Diagnose failures, fix confirmed issues in this checkout, and run the affected tests." \
  --event-note "Read the timer log. On Ready, begin the next CI check. On Expired, end the loop." \
  --interval 600 \
  --duration 3600 \
  --max-iterations 4 \
  --client codex \
  --session "$AGENT_SESSION_ID" \
  --remote "unix:///path/to/app-server-control.sock"

# Set this from init output.
LOOP_STATE=/tmp/.wait-loop/PROJECT/LOOP.json

# After performing iteration 1:
python /path/to/wait/src/waitctl.py loop -- complete \
  --state "$LOOP_STATE" \
  --summary "CI is still running"

# Set this from complete output.
WATCH_ID=WATCH_ID_FROM_COMPLETE

# complete has registered the next timer through the service.
```

After registering each timer, use its watch ID to set up delivery before ending the turn. [Client setup](clients.md)

When a timer fires, the service sends `$wait loop resume {short_id} — {task label}`. Look up the full watch ID and result. If the event is `exited`, the exit code is `0`, and stdout is `Ready`, acknowledge the timer with `begin` before running the task. [How to resume](../SKILL.md#resume-messages)

```bash
python /path/to/wait/src/waitctl.py loop -- begin \
  --state "$LOOP_STATE" \
  --event-id "$WATCH_ID"
```

Skip the iteration if `begin` reports a duplicate or returns `completed` because the deadline has passed. For a new iteration, delegate by default. The main agent verifies the outcome and calls `complete`.

If the timer reports `Expired` in stdout, end the loop with `expire`.

```bash
python /path/to/wait/src/waitctl.py loop -- expire \
  --state "$LOOP_STATE" \
  --event-id "$WATCH_ID"
```

## State and limits

If you omit `--state`, `init` creates `/tmp/.wait-loop/<project-name>-<path-hash>/loop-<id>.json` using the nearest Git root. Use the full path from the response. On macOS it may start with `/private/tmp`.

Use `waitctl loop` to manage the loop through `waitd`. For direct access to the state file, use `worker.py loop`. The file survives service restarts and records the task, client and session, endpoint, schedule, watch ID, current phase, and run history. Set delivery and stop conditions at initialization.

- `--label` sets the summary in wake messages and defaults to `loop timer`. The full `--task` stays in the loop state.
- `--duration` limits the complete loop and defaults to 24 hours.
- `--max-iterations` optionally limits successful iterations.
- `--remote` sets the Codex endpoint for every timer. If omitted, the timers use the default app-server control socket.

After `complete`, the service registers `worker.py loop due --wait` with a deadline 60 seconds after `next_run_at`. Wait saves the state path and endpoint before registering the timer so it can restore a missing timer after a restart, without repeating the previous iteration. Timers go through the same delivery checks as a standalone wait. Their logs sit next to the state file and include the watch ID in the filename.

## Recovery and cancellation

- `show --state FILE` reads current state.
- `cancel --state FILE` prevents future iterations. An active timer exits when it checks whether it still belongs to the loop, either while waiting or before a delivery retry.
- If an iteration fails or is interrupted, inspect its state and evidence before retrying. Apply and verify authorized fixes in the same iteration. A blocked iteration stays `running` with no next timer. Report the blocker and state-file path so the loop can resume from that iteration.
- Run `waitctl loop -- show --state FILE` to restore any missing timer registration using the saved watch ID. Wait leaves interrupted programs for you to inspect. After a timeout, startup error, interruption, or delivery failure, start with `waitctl show WATCH_ID` and the timer log. Then run `due --state FILE --watch-id ID` once. Call `begin` for `Ready` or `expire` for `Expired`.
- For a Goal monitor, pass `--goal-state FILE --goal-node ID` to `init`. The service reports these links in goal responses and cancels the monitor when its goal is no longer open or its node finishes. Timer ownership and `begin` also check the link.

Timer events do not grant authority for external mutations performed by the repeated task. Re-check current state and existing authorization on every iteration.
