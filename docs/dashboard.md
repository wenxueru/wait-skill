# Wait dashboard

## Open your session

[Install Wait](../README.md#install) on the host where your tasks run. Pass the conversation's session ID to get its dashboard URL.

```sh
python /path/to/wait/src/waitctl.py dashboard --session "$AGENT_SESSION_ID"
```

Open the returned HTTP URL in your browser. The dashboard gets its data from `waitd`. To start in the map view, append `&view=graph` to the URL.

Use **Settings** to change the language or theme. The default is English in light mode. The browser saves your choices separately for each host and port.

## Session scope

| Session menu | Shows |
| --- | --- |
| **Current session** | The session from the original link |
| A session ID | Only the Waits, Loops and Goals in that session |
| **All sessions** | Every task registered with this `waitd` |

Open the session menu to load session IDs and task counts. You can search by ID. Switching sessions keeps the task tab and list or map view but clears the selected task. Choose **Current session** to return to the original session.

The `dashboard` command uses `--session` or reads `CODEX_THREAD_ID`. To register a saved Goal, use `dashboard --state /absolute/path/goal.json`. If neither of the session settings is present, the command uses the owner saved in the Goal. Use `--all-sessions` for a machine-wide view. A bare dashboard URL shows an empty task view.

The session summary links to the first task that needs attention. Expand **More to review** to see the rest. The summary shows a separate count for events waiting for the connection to return.

## Share updates

When a Wait, Loop or Goal command returns a `dashboard_url`, use it to link to the task. The link selects the session and task, along with a Goal node when available. If you are forwarding the dashboard, keep the full query string when you replace the address.

Share the link when you first hand over a task, when there is a meaningful update to its progress, status, result or blocker, or when the user asks for it.

## Task views

| Tab | List and details | Map |
| --- | --- | --- |
| **Waits** | Standalone and linked waits, with query and delivery status, results and the full event note | Parent Goal or Loop and any recorded Goal dependencies |
| **Loops** | Current iteration, schedule, deadline and run history | Parent Goal and a card for each Loop |
| **Goals** | Nodes, acceptance criteria, results and final verification | Dependencies between tasks |

The dashboard opens on **Waits**. Tab counts show current Waits, active Loops and open or paused Goals.

### Visibility and filtering

| Scope | Records |
| --- | --- |
| **Current tasks** (default) | Work in progress or waiting to continue, including events awaiting delivery |
| **Needs attention** | Unresolved failures and delivery results to check |
| **History** | Ended tasks and events their parent has handled or replaced, newest first |
| **All tasks** | Every retained record in that session and tab |

Each scope shows a count. Switching sessions keeps the scope. Changing tabs resets it to **Current tasks**. A task's scope can change as it progresses. Available history follows the [waitd retention rules](waitd.md#service-lifecycle).

Search by title or ID. You can select several statuses to include tasks that match any of them. The scope changes to **All tasks** if the matches span more than one scope. To clear the status filter, choose **All tasks** in the status menu.

## List and details

| Column | What to look for |
| --- | --- |
| **Dependencies / Parent task** | Links to the recorded relationships, or **None** |
| **Next step** | The original event note, or `—` |
| **Status** | Hover, focus or tap for an explanation specific to that task type |
| **Duration / Updated** | Click to cycle through descending, ascending and default order. Unknown values sort last. |

Task links open the exact record and work in a new tab. An unavailable record is shown as plain text. Select a task to see its notes, timing, result and related tasks. To control a linked wait, open its parent Goal or Loop.

In Wait details, **Wake status** shows the next retry, confirmed delivery or why you should check the original conversation. Expand **Details** for the event ID, log and delivery record.

Live updates keep your filters, sort order and drafts. When sorting by duration moves a row, keyboard focus stays where you left it.

## Timing

The **Duration** column shows how long the current phase has lasted when that timing is available. The details also show the total time, including waits. The browser updates elapsed time every second.

A Goal node gets a new phase start time when its wake is handled. The total still counts from the original start. A Wait starts counting at submission. A Loop starts at initialization, and its phase changes as iterations run or get scheduled.

The clock stops when the record ends. Missing values show **Not started** or `—`. Timestamps use the browser's time zone. Hover over one to see the full value.

## Map controls

- The map shows recorded dependencies and current Loop timers. You can open a node that appears to explain a relationship, though it is outside the filtered task count. Independent waits have their own nodes.
- Filters dim other nodes in a Goal map. Wait and Loop maps adjust to show the relationships of matching tasks. Dagre lays out the graph to reduce crossings.
- Drag from anywhere on the map or scroll to move it. Click or tap a node to open its details. Zoom with the slider, the **+** and **−** buttons, Ctrl + scroll or a trackpad pinch.
- **Fit** centers and scales the full map. **100%** restores its original size. With the map focused, use `+` or `-` to zoom, `0` for 100%, or `f` to fit. You can still pan after fitting, and live updates keep your position.
- A Loop card groups its timers and shows the round, interval or next run, latest result and counts of matching and failed timers. Loop details show the last five completed iterations, plus a timer history that expands to link to the original Wait records. Filters still count those records individually.
- Open **?** for help with the controls and connections. Select a task to see its full notes and results.

## Change tasks

| Control | Effect |
| --- | --- |
| Add a DAG node | Save its title, type, dependencies, acceptance criteria and read/write scope |
| Edit a pending node | Change its title, dependencies and acceptance criteria |
| Retry a failed node | Set it back to pending. The agent checks the user's authorization before retrying external work. |
| Pause or resume a Goal | Stop or allow new dispatches |
| Cancel a Goal | Cancel unfinished nodes and keep completed results |
| Cancel a Wait | Stop its waiting program |
| Cancel a Loop | Prevent future iterations |

Pausing or cancelling a Goal leaves any running agent or external job in place. Page controls change the saved task state. Send a message in the conversation if you need the agent to act right away.

## How the agent and page cooperate

- Use Wait, Loop and Goal commands to update the records that feed the dashboard. Reread the records before dispatching work so you see edits, pauses and cancellations made from the page.
- The browser loads bundled assets and receives changes over server-sent events (SSE). Live updates run independently of agent turns.
- The dashboard API uses the session in the URL for task state, the event stream and actions. Each OS user shares a default `waitd`. Session selection filters tasks. Use separate state files for independent tasks.
- Goal and Loop commands each run in their own queue. Watchers can run in parallel and deliver events back to their owning conversations.

For manual continuation, pass the session ID and `--no-notify` to `start` or `loop -- init`. The task stays on the dashboard. Run `waitctl follow WATCH_ID --timeout SECONDS --brief` to collect the event and follow the [resume workflow](../SKILL.md#resume-messages).

## App preview and remote access

The server listens on `127.0.0.1`. An app preview or SSH tunnel can expose that port at a different loopback address. Once forwarding is in place, run the command with `--base-url` to print a link for your browser. It replaces the host and port in the output and keeps the URL query.

```sh
python /path/to/wait/src/waitctl.py dashboard --session "$AGENT_SESSION_ID" --base-url http://localhost:63671
```

For example, if the dashboard listens on port 35857 on `HOST`, run SSH from your local machine to forward it to port 63671.

```sh
ssh -N -L 127.0.0.1:63671:127.0.0.1:35857 HOST
```

Open `http://localhost:63671/` with the original query string. That keeps the session, task, node and view selected in the original link.

- Use HTTP with `localhost`, `127.0.0.1` or `[::1]`. Explicit ports must be between 1 and 65535.
- If a request sends an `Origin` header, it must match the URL's scheme, host and effective port.
- Keep the forwarding listener on loopback. Anyone who can reach it can use the dashboard controls.

## Updating a running installation

When repairing preview access, keep the current `waitd` running while it has active watchers. If the client reports a version mismatch, use the installation that matches the running service. Once its watches finish, follow the [service lifecycle](waitd.md#service-lifecycle) to switch versions.
