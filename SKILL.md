---
name: wait
license: Apache-2.0
description: Wait for external events and resume work, run bounded loops, or manage work with persistent task graphs.
---

# Wait

Use a read-only program to observe external state. `waitd` saves the result and wakes the owning agent. Resolve scripts from this installation and run them in the user's project directory.

Use a Python 3.11+ interpreter with this installation's dependencies. For first use after installation by a skill manager or plugin directory, follow [Python setup](README.md#python-setup). A setup-only request ends after checking readiness.

## Choose a mode

| Request | Read |
| --- | --- |
| `$wait <condition>` — one external condition | [Wait](docs/wait.md) |
| `$wait loop <interval>: <task>` — bounded repetition | [Loop](docs/loop.md) |
| `$wait goal <objective>` — a persistent task graph | [Goal](docs/goal.md) |
| View Wait, Loop and DAG for the current session | [Dashboard](docs/dashboard.md) |

Use `/wait` on slash-command clients. Enter Goal only when requested or resuming a saved goal; a long wait may use a bounded Loop for periodic health checks. Read the selected mode and the [client adapter](docs/clients.md).

## Start a wait

1. Set a finite timeout. Use `--label` for a concise, plain-language summary that makes sense on its own. Save follow-up steps, acceptance checks, and recovery details in the single-line `event_note`.
2. Submit the waiting program and verify startup. `waitd` manages deadlines, locks, logs, and delivery.
3. Verify the wake path before ending the turn. Codex uses the owning app-server. Claude Code needs a native background `follow --brief` task. Desktop can close while `waitd` and app-server stay running on the execution host. To handle events manually, use `--no-notify` with the owning session and block on `follow --brief`.

## Visualization

- **Maintain tasks, not the page.** waitd derives the dashboard from normal Wait/Loop/Goal state. Do not author HTML, maintain page summaries, or add page-specific bookkeeping.
- **Link meaningful updates.** Include `[Dashboard](ACTUAL_URL)` when first sharing a task or reporting a substantive change in its progress, state, result or blocker. Callback handling alone does not require a link if nothing changed. Ordinary replies and unchanged status reports need no repeated link; provide it when the user asks.
- **Use the owning session's URL.** Prefer the command's `dashboard_url`; otherwise obtain it with `dashboard --session CURRENT_SESSION_ID`. Reuse the panel and a known working forwarded origin, preserving the full query. Use `--all-sessions` only when requested. If no usable link is available, explain why; do not invent one or substitute a demo.
- **Respect page controls.** They update the same task state: reread before dispatch and honor user edits, pause and cancellation. No extra acknowledgement is needed. For [preview or SSH access](docs/dashboard.md#app-preview-and-remote-access), keep active waitd running rather than restarting it to obtain a link.

## Resume messages

```text
$wait [goal|loop] resume <short-id> — <task label>
```

The message shows the first eight characters of the event ID and a task summary that makes sense on its own. Keep detailed instructions and evidence in the watch record, linked task state, or logs.

1. **Root checks and acknowledges.** Run `python /path/to/wait/src/waitctl.py show ID --brief`. Use the full ID and saved task state to verify ownership, dismiss stale or duplicate events, and acknowledge as required by the mode. Use a longer ID from `list` if the prefix is ambiguous. For a paused Goal, record the current event and defer follow-up until it resumes. Honor cancellations.
2. **One subagent handles follow-up by default.** Use fresh context when supported. Pass the full ID, working directory, task state or node, and authorized scope. The subagent uses `show ID` to read the full note and follows the saved references for instructions, acceptance checks, and evidence. It verifies live state and rechecks for pause or cancellation before making changes. For ongoing work, diagnose failures or stalls and verify authorized fixes. For notification-only work, verify the result. Return the outcome, changes, evidence locations, and blockers.
3. **Root accepts the outcome.** In the same turn, recheck task state and acceptance evidence. Record completion, preserve the blocker, or open the next wait. Check the original operation before retrying. Report the outcome to the user and keep details with the evidence. Handle the work directly when delegation is unavailable, the user requests it, or the event needs only acknowledgement.

If interrupted after acknowledgement, rejoin any active subagent. Otherwise check the recorded effects before resuming unfinished work.

## Inspect and recover

- `status` inspects saved state. Goal supports user-requested `pause|resume|cancel`; Loop supports `cancel`.
- Read [service operations](docs/waitd.md) for daemon management and recovery. Keep credentials out of arguments, state, logs, and notifications.
