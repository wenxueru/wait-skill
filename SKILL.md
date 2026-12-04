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

1. Set a finite timeout and write the next action in a single-line `event_note`. For work that continues after the wait, include what to verify and any planned recovery.
2. Submit the waiting program and verify startup. `waitd` manages deadlines, locks, logs, and delivery.
3. Verify the wake path before ending the turn. Codex uses the owning app-server. Claude Code needs a native background `follow` task. Desktop can close while `waitd` and app-server stay running on the execution host. To handle events manually, use `--no-notify` with the owning session and block on `follow`.

## Visualization

- **Maintain tasks, not the page.** waitd derives the dashboard from normal Wait/Loop/Goal state. Do not author HTML, maintain page summaries, or add page-specific bookkeeping.
- **Link meaningful updates.** Include `[Dashboard](ACTUAL_URL)` when first sharing a task or reporting a substantive change in its progress, state, result or blocker. Callback handling alone does not require a link if nothing changed. Ordinary replies and unchanged status reports need no repeated link; provide it when the user asks.
- **Use the owning session's URL.** Prefer the command's `dashboard_url`; otherwise obtain it with `dashboard --session CURRENT_SESSION_ID`. Reuse the panel and a known working forwarded origin, preserving the full query. Use `--all-sessions` only when requested. If no usable link is available, explain why; do not invent one or substitute a demo.
- **Respect page controls.** They update the same task state: reread before dispatch and honor user edits, pause and cancellation. No extra acknowledgement is needed. For [preview or SSH access](docs/dashboard.md#app-preview-and-remote-access), keep active waitd running rather than restarting it to obtain a link.

## Resume messages

```text
$wait [goal|loop] resume <short-id> — <event note>
```

The ID shows its first eight characters. The note is displayed unchanged and in full, falling back to the label when omitted.

1. Run `python /path/to/wait/src/waitctl.py show SHORT_ID`. Its `resume` object supplies the full event ID, log path, mode state/node, and note. For an ambiguous prefix, use `list` to find a longer ID.
2. Use the full ID to check ownership and skip stale or duplicate events. Read the log as evidence and acknowledge the event as required by the mode.
3. Recheck live and saved task state. Honor pauses and cancellations, and use the user's request to determine which actions are authorized.
   - For notification-only requests, report the verified result.
   - For ongoing work, continue the task. Diagnose failures, timeouts, or stalls, and carry out and verify authorized repairs in the same turn. Check the original operation before retrying or starting another wait.
   - If recovery is blocked, preserve the unfinished state and evidence, finish other authorized work, and report what is needed to continue.

## Inspect and recover

- `status` inspects saved state. Goal supports user-requested `pause|resume|cancel`; Loop supports `cancel`.
- Read [service operations](docs/waitd.md) for daemon management and recovery. Keep credentials out of arguments, state, logs, and notifications.
