---
name: wait
license: Apache-2.0
description: Wait for external events and resume work, run bounded loops, or manage work with persistent task graphs.
---

# Wait

Have a read-only program check the external condition. `waitd` saves the result and wakes the agent in the original session. Use scripts from this installation and run them from the user's project directory.

Run Wait with Python 3.11 or later and the dependencies for this installation. If a skill manager or plugin installed the files, follow [Python setup](README.md#python-setup) before first use. If the user only asks for setup, verify that Wait is ready and report the result.

## Choose a mode

| Request | Read |
| --- | --- |
| Wait for a condition with `$wait <condition>` | [Wait](docs/wait.md) |
| Repeat a task with `$wait loop <interval>: <task>` | [Loop](docs/loop.md) |
| Track an objective with `$wait goal <objective>` | [Goal](docs/goal.md) |
| View this session's waits, loops, and goals | [Dashboard](docs/dashboard.md) |

Use `/wait` on clients that invoke skills with slash commands. Use Goal when the user requests it or when resuming a saved goal. During a long wait, you can use a Loop with a stop condition to check health periodically. Read the guide for the mode you choose and the [delivery instructions for your client](docs/clients.md).

## Start a wait

1. Set a timeout. Write a short, self-contained task summary in `--label`. Put follow-up steps, acceptance checks, and recovery details in the single-line `event_note`.
2. Submit the waiting program and verify startup. `waitd` manages deadlines, locks, logs, and delivery.
3. Before ending the turn, check that the result can reach the original session.
   - Codex uses that session's app-server. You can close Desktop as long as `waitd` and app-server stay running on the host.
   - Claude Code needs a `follow --brief` task running in the client's background.
   - For manual follow-up, keep the session ID, pass `--no-notify`, and wait on `follow --brief`.

## Visualization

- **Update the task state.** `waitd` builds the dashboard from Wait, Loop, and Goal records. The dashboard needs no hand-written HTML, summaries, or separate records.
- **Share the link with real updates.** Include `[Dashboard](ACTUAL_URL)` when introducing a task, when its progress, status, result, or blocker changes, and when the user asks.
- **Link to the right session.** Use the returned `dashboard_url` or run `dashboard --session CURRENT_SESSION_ID`. Reuse the panel and any working forwarded address, keeping all query parameters. Use `--all-sessions` only on request. If you can't get a working link, say why.
- **Honor changes made in the dashboard.** Its controls update the same task records. Read them again before dispatching work and honor edits, pauses, and cancellations. The controls need no separate acknowledgement. Leave any active `waitd` running when setting up a [preview or SSH connection](docs/dashboard.md#app-preview-and-remote-access).

## Resume messages

```text
$wait [goal|loop] resume <short-id> — <task label>

$wait resume — 2 events
- wait 8934d9b3 — Training finished
- goal 8a730d44 — Check the export
```

Each entry shows a task label and the first eight characters of the event ID. If two IDs share that prefix, Wait shows the full IDs. Keep instructions and evidence in the watch record, task state, or logs.

When Codex groups events, check and acknowledge each valid event before starting longer work. Run independent tasks in parallel as slots allow. Take turns editing shared state and report the results together.

1. **The main agent checks the event.** Run `python /path/to/wait/src/waitctl.py show ID --brief`. Check the full ID against the saved task, skip stale or duplicate events, and acknowledge according to the mode's guide. If the prefix is ambiguous, get a longer ID from `list`. For a paused Goal, record the current event and continue when the Goal resumes. Honor cancellations.
2. **Default to one subagent per event.** Give it the full ID, working directory, task state or node, and authorized scope. Use a fresh context if available.

   The subagent runs `show ID` and follows the saved references for instructions, acceptance checks, and evidence. It checks live state and looks for a pause or cancellation before making changes. For ongoing work, it diagnoses failures or stalls and verifies any authorized fixes. For notification-only work, it checks the result. It reports the outcome, changes, evidence, and any blockers.
3. **The main agent verifies the result.** Check the task state and acceptance evidence in the same turn. Record completion, note what is blocking progress, or set up the next wait. Before retrying, find out what happened to the original operation. Tell the user the outcome and keep supporting details with the evidence. Handle follow-up directly if no subagent is available, the user asks you to, or the event just needs acknowledgement.

If work stops after acknowledgement, reconnect to any subagent that's still running. If none is running, check what already happened before picking up the unfinished work.

## Inspect and recover

- For a status request, use `waitctl show ID` for a watch, `waitctl goal -- show --state FILE` for a Goal, or `waitctl loop -- show --state FILE` for a Loop. At the user's request, a Goal can be paused, resumed, or cancelled. A Loop can be cancelled.
- Read [service operations](docs/waitd.md) for daemon management and recovery. Keep credentials out of arguments, state, logs, and notifications.
