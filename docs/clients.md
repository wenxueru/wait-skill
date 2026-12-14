# Client delivery

[简体中文](clients.zh-CN.md)

Wait sends each event to the session specified when the watch was submitted. The message includes a short event ID and a task summary. Run `waitctl show SHORT_ID --brief` to find the full ID, log path, and any linked Goal or Loop state. For the full record and its note, run `waitctl show SHORT_ID`.

| Client | Delivery | Invocation |
| --- | --- | --- |
| Codex | Direct app-server `turn/start` | `$wait`, `$wait loop`, `$wait goal` |
| Claude Code | Background Bash task running `waitctl.py follow` | `/wait`, `/wait loop`, `/wait goal` |

Use `--session ID` for the owning conversation. `--thread` remains an alias. With `--no-notify`, the task stays on the dashboard and you can retrieve the event manually with `follow --brief`.

## Codex

### Configure the endpoint

Submit with `--client codex --session ID`. Wait records the selected app-server endpoint with the watcher.

| `--remote` | Endpoint | Submission check |
| --- | --- | --- |
| Omitted or `unix://` | `$CODEX_HOME/app-server-control/app-server-control.sock` (`CODEX_HOME` defaults to `~/.codex`) | WebSocket upgrade before the waiting program starts |
| `unix:///absolute/path` | App-server control socket at that path | WebSocket upgrade before the waiting program starts |
| `ws://host:port` or `wss://host:port` | Explicit WebSocket server | Recorded as configured, then checked on delivery |

If the Unix socket check fails, submission fails with `notification_unavailable` and the log records `query_status: not_started`. Use the app-server control socket for local delivery. Desktop uses `~/.codex/ipc/ipc.sock` for its own communication.

If the endpoint requires a token, export it in the daemon's environment and pass the variable name with `--resume-arg=--remote-auth-token-env=VARIABLE_NAME`.

### Delivery and recovery

`waitd` groups pending events for the same Codex session into one message. A single event goes out immediately. Different sessions can receive messages in parallel. The adapter loads the thread if needed and keeps its model, workspace, and approval settings.

- The batch size follows the [subagent limit](https://learn.chatgpt.com/docs/agent-configuration/subagents) for the thread's working directory. Wait reads `agents.max_concurrent_threads_per_session` or its older name `agents.max_threads` from the target app-server. If the server reports no limit, Wait sends one event at a time.
- Events must share an endpoint, authentication settings, and delivery timeout. Each keeps its own ID, result, retry policy, and acknowledgement. Events in a successful batch share a turn ID.

| Delivery state | What happens |
| --- | --- |
| Busy or offline before `turn/start` | Wait saves the result and retry time. New events leave existing retry times intact. Retries keep the same event ID across restarts. |
| `started` | The app-server returned a turn ID. The root agent checks the event and accepts the task result separately. |
| `unconfirmed` | Wait may have started a turn and won’t send the event again automatically. Check the original conversation before retrying. |
| Legacy `queued` | The previous adapter accepted the event for delivery. Check the original conversation to see whether it was processed. |

Wait increases the delay between retries up to five minutes. By default, it stops after 12 explicit rejections. A busy session or an offline endpoint leaves the event pending without counting against that limit. Each Codex attempt times out after 60 seconds by default. Before sending, Wait checks for cancellation and confirms that any linked Goal or Loop still owns the watch.

After delivery, the root agent acknowledges a Goal event with `wake` or starts a ready Loop iteration with `begin`. A Goal watcher holds its lock while waiting for acknowledgement, up to the acknowledgement deadline. For transport details, see the [app-server lifecycle](https://learn.chatgpt.com/docs/app-server).

### Desktop closed and remote execution

Run `waitd` on the host that runs the waiting program and connect it to the app-server for that session. Wait can deliver events with Desktop closed as long as both services are running. If closing Desktop stops the app-server, Wait keeps pending events on disk and retries when the same endpoint is reachable. You may still need to open Desktop for approvals or tools that run there.

## Claude Code

1. Submit with `--client claude --session ID` and keep the watch ID.
2. Run this command as a background Bash task in the same session.

   ```bash
   python /absolute/path/src/waitctl.py follow WATCH_ID --timeout 3600 --brief
   ```

3. Choose a finite timeout long enough to reach the watch deadline. Keep the background task ID, then end the turn.
4. When the command returns, use its `watch_id` to resume the task. [Resume workflow](../SKILL.md#resume-messages)

If you reopen the conversation, run the same command with the same watch ID. If the watch already finished and its record is still available, the command returns immediately.

`native_pending` means the event is saved and ready for `follow`. A Goal watch keeps its lock until `wake` acknowledges the event or the notification deadline expires. On expiry, Wait saves `unconfirmed` and retains the event for recovery.
