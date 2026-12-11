# `$wait goal`: save and resume a task graph

English | [简体中文](goal.zh-CN.md)

Goal is for work with dependencies and results to verify. The main agent saves the task graph so work can resume in a later turn. Use `$wait goal <objective>` when the user asks for a Goal or wants to resume one. Slash-command clients use `/wait goal`. Use `status <state-file>` to check progress and use `pause` or `cancel` on request.

## Workflow

1. Run `init` and keep the returned `state_file`. Give each node a clear task, dependencies, inputs, allowed write paths, required artifacts, and acceptance checks. Add dependencies before the nodes that use them and keep the graph acyclic.
2. Run `show`, `check`, and `ready` at startup, after resuming, and before assigning work. Honor edits, pauses, and cancellations. After saving a change, sync node IDs and final verification to the client's Todo if there is one. Keep the evidence used to verify the results. [Dashboard](dashboard.md)
3. Call `start` before working on a local or external node. For an agent node, call `prepare-agent` and include the returned token when you assign the task. Dispatch once, then record the child's ID with `start --dispatch-token ... --agent-id ...`. Parallelize work that can be verified separately and writes to different paths. Keep tightly coupled tasks with one agent.
4. Verify the result before calling `complete`. Use `fail` to record a failure and `add --reason` to record newly discovered work. The main agent updates the graph and shared Todo. Children send evidence, artifacts, changes, and questions only to the main agent. Leave communication and further delegation to the main agent.
5. Keep working while tasks are ready, results need review, or the goal needs verification. When waiting on a running subagent, use runtime events that reach this session. For an external task, prepare and activate a wait as shown below. Before ending the turn with work still open, confirm what will wake the session or record what is blocking progress, paused, or cancelled.
6. Once all nodes are complete, check the original request again. Add any missing work. When the objective is met, save the evidence with `verify`, call `finish`, and complete the final Todo item.

The user may be away. Keep the work non-interactive and make reversible choices within the original authorization. If progress depends on input or permission you do not have, record the blocker and state-file path, finish other authorized work, and leave the saved goal for the user to resume. Use the original request to determine which actions are authorized after a watcher event.

## State model

By default, Goal saves state at `/tmp/.wait-goal/<project-name>-<path-hash>/goal-<id>.json`. The project comes from the nearest Git root, and the path hash keeps same-named checkouts separate. Keep the returned `state_file` path. On macOS it may start with `/private/tmp`. Pass `--state` to choose another location.

| State | Values / rules |
| --- | --- |
| Goal status | `open`, `paused`, `completed`, `cancelled`. The last two are terminal. |
| Node kind | `local` root work, bounded `agent` work, or `external` state |
| Node status | `pending`, `dispatching`, `running`, `waiting`, `completed`, `failed`, `cancelled` |
| Derived activity | `idle`, `ready`, `dispatching`, `running`, `waiting`, `orphaned_wait`, `blocked`, `awaiting_verification`, `verified` |

```mermaid
flowchart LR
    pending -->|start local/external| running
    pending -->|prepare-agent| dispatching
    dispatching -->|attach child ID| running
    running -->|prepare + activate external wait| waiting
    waiting -->|wake| running
    running -->|accept| completed
    running -->|fail| failed
    failed -->|retry| pending
```

`ready` lists nodes whose dependencies have finished and that can run safely. A node with unknown write paths can run alongside read-only work and runs separately from other writers. Path comparison ignores case. If a `dispatching` node still needs to be reconciled, no new node is listed as ready. This prevents duplicate subagents.

When a command changes state, it locks the file, validates the change, appends an event, and replaces the file atomically. Failed commands save no changes. An exact duplicate `wake` leaves `updated_at` alone. Use the current state to decide what to do and `events` to see how it got there.

## Commands

Run the examples from the user's project directory and replace `/path/to/wait` with the skill's installation path.

```bash
python /path/to/wait/src/waitctl.py goal -- init \
  --objective "Ship the API after tests and health checks pass" --session "$AGENT_SESSION_ID"
# Set GOAL_STATE to the returned state_file.
python /path/to/wait/src/waitctl.py goal -- add --state "$GOAL_STATE" \
  --id test --title "Run tests" --kind local --write-path tests \
  --acceptance "The test suite passes" --expects-artifact test-report
python /path/to/wait/src/waitctl.py goal -- add --state "$GOAL_STATE" \
  --id deploy --title "Wait for readiness" --kind external --read-only \
  --depends-on test --input test-result=test --acceptance "Deployment is Ready"
python /path/to/wait/src/waitctl.py goal -- start --state "$GOAL_STATE" --id test
# Execute and verify the node before recording its result.
python /path/to/wait/src/waitctl.py goal -- complete --state "$GOAL_STATE" \
  --id test --summary "All tests passed" --artifact test-report
```

`--input NAME=DEPENDENCY_ID` names an input from a direct dependency. Declare `--read-only` or list each write path with a separate `--write-path`. If neither is set, the write scope is unknown. Pass each artifact declared with `--expects-artifact` to `complete` as `--artifact`. Use `add --before PENDING_ID --reason TEXT` for newly discovered work that must run before a pending node.

| Commands | Purpose |
| --- | --- |
| `show`, `check`, `ready`, `events` | View state and progress, scheduling issues, nodes ready to run, or event history |
| `edit --id ID --title TEXT --depends-on ID --acceptance TEXT` | Replace a pending node's title, dependencies, and acceptance checks. Repeat the last two flags for multiple values or omit them to clear their lists. |
| `prepare-agent --id ID` | Reserve dispatch and keep the returned token |
| `start --id ID --dispatch-token TOKEN --agent-id AGENT` | Attach the child already created for that token |
| `abort-agent --id ID --dispatch-token TOKEN` | Release a reservation only after proving no child is live or terminating it |
| `fail --id ID --summary TEXT` | Record failure and clear the wait |
| `retry --id ID` | Archive a failed attempt and reset the original node to pending |
| `pause`, `resume`, `cancel` | Control scheduling at the user's request. To forcibly stop a running job or child, use its own controls. |

All commands above take `--state FILE`. Cancellation marks unfinished nodes as cancelled and keeps completed or failed nodes and prepared dispatch tokens for recovery. `retry` resets the node in the graph. Check the original authorization before retrying an external operation or deployment.

## External waits

First start the external node and prepare a read-only program. Write an `event_note` that tells the agent what to do when it wakes, then submit and activate the wait. [Waiting program](wait.md)

```bash
python /path/to/wait/src/waitctl.py goal -- wait --state "$GOAL_STATE" \
  --id deploy --label "deployment api" --event-note "Wake the node, then check deployment health or diagnose the failure" \
  --timeout 3500 -- env PYTHONPATH=/path/to/wait/src python /tmp/check_deployment.py
# Set WATCH_ID from the response.
python /path/to/wait/src/waitctl.py goal -- activate-wait \
  --state "$GOAL_STATE" --id deploy --watch-id "$WATCH_ID"
```

`wait` creates the watch ID and file paths, submits the watcher, and checks its startup receipt. The response includes `watch_id`, `log_file`, and `activation_deadline`. At this point the node is still `running` and the wait is `prepared`. The service holds the lock until `activate-wait` moves the node to `waiting` and starts the program. If you omit the program, use the returned `start_argv` to submit the prepared wait manually.

Confirm the client can receive the wake message before ending the turn. [Client setup](clients.md)

```text
$wait goal resume {short_id} — {task label}
```

Look up the full watch ID and check the saved result. Pass the event you actually received to `wake`. [How to resume](../SKILL.md#resume-messages)

```bash
python /path/to/wait/src/waitctl.py goal -- wake --state "$GOAL_STATE" \
  --id deploy --event-id "$WATCH_ID" --event exited
```

`wake` records the event and moves the node back to `running`. If the event is `watcher_failed`, read the full record for a result the program may have saved earlier. Add a separate repair node for authorized changes outside the original node's scope.

- Use `complete` when the node passes its acceptance checks.
- Register another wait when an external condition is still pending.
- Use `fail` to record an unresolved failure.

The watcher holds its lock until the event is acknowledged or the acknowledgement deadline passes. Run `wake --help` for the event types it accepts.

If a long wait needs periodic health checks, attach a loop with `loop init --goal-state FILE --goal-node ID`. [Loop](loop.md)

## Recovery

- **`dispatching`** Match the saved token to a running subagent and attach it to the node. If no child is live or the child has been stopped, release the reservation with `abort-agent` and the token.
- **`running`** Finish local work, activate a prepared external wait, or wait for the subagent's next event.
- **`waiting`** Confirm that the watcher still belongs to the node and that the session can receive its event before suspending.
- **`orphaned_wait`** No watcher is holding the lock on record. Check the original wait, run `abort-wait --state FILE --id ID --watch-id CURRENT_ID`, then prepare a new wait on the same node. Use the same steps if preparation failed or was interrupted. The watch ID check protects any newer wait.
- **`blocked`** Record the dependency and the decision needed. If an external retry is authorized, reuse the failed node so dependent work stays connected.
- **`awaiting_verification` or `verified`** Verify the original objective or finish the goal, respectively.

If a Goal wait is invalidated or cancelled, its watcher exits the next time it checks ownership or before retrying delivery. Keep node IDs, dispatch tokens, watch IDs, and evidence when resuming. Use the original request to check what remains authorized.

## Finish

```bash
python /path/to/wait/src/waitctl.py goal -- verify --state "$GOAL_STATE" \
  --summary "The original request is satisfied" --check "tests passed" --check "health is Ready"
python /path/to/wait/src/waitctl.py goal -- finish --state "$GOAL_STATE" \
  --summary "Release completed. Tests and health checks passed."
```

`verify` requires at least one node and all nodes complete. `finish` requires saved verification. Completed nodes and goals retain a result and completion time. The state file and evidence remain available after completion.
