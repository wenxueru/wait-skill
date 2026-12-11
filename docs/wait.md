# `$wait`: one external condition

English | [简体中文](wait.zh-CN.md)

A read-only program watches the external system. `waitd` saves the result and wakes the session that started the wait so the agent can pick up the task.

## Workflow

1. Write and test a program that can tell whether the task succeeded, failed, or stopped making progress. The program can block, listen for events, or poll on its own while the agent is idle.
2. Set a timeout and write a single-line `event_note` telling the agent what to do when it wakes. Then submit the program.

   ```bash
   python /path/to/wait/src/waitctl.py start -- \
     --label "deployment api" --event-note "If ready, verify API health. If failed, inspect logs, fix confirmed issues in this repo, and run checks" \
     --client codex --session "$AGENT_SESSION_ID" --timeout 3600 \
     -- env PYTHONPATH=/path/to/wait/src python /tmp/check_deployment.py
   ```

   The first `--` separates the `waitctl start` options from the watcher options. The second starts the program argument list, which `waitd` runs without a shell. Wait generates the log and lock paths and event ID by default.
3. Look for `query: verified` and an explicit `delivery` state. Keep `watch_id`, `log_file`, `lock_file`, and `deadline`. A watcher that is still running must hold its lock, but a fast program may have finished by the time you get the response. If the client cannot confirm startup within five seconds, it cancels the watcher and exits with an error.
4. Set up delivery for your client, then end the turn. Locks prevent duplicate watches for the same project, client, session, endpoint, label, and program. [Client setup](clients.md)
5. When `$wait resume {short_id} — {task label}` arrives, check the evidence and continue the task. Update the client's Todo after accepting the result, if available. [How to resume](../SKILL.md#resume-messages)

Without `--session`, Wait saves the result for manual retrieval. Waits attached to a Goal node also need activation. [Goal external waits](goal.md#external-waits)

## Waiting-program contract

If the deployment writes a success or failure marker, save this example as `/tmp/check_deployment.py`.

```python
import json
from pathlib import Path
from polling import poll

def query():
    return {
        "failed": Path("/tmp/deploy.failed").exists(),
        "done": Path("/tmp/deploy.done").exists(),
    }

def evaluate(data):
    if data["failed"]:
        return {"ok": False, "reason": "Deployment failure marker exists"}
    if data["done"]:
        return {"ok": True, "next": "Check service health"}
    return None

print(json.dumps(poll(query, evaluate, interval=5, timeout=3500)))
```

`poll(query, evaluate, ...)` returns as soon as `evaluate` returns something other than `None`. Both `False` and an empty list end the wait. Because both functions run in the same process, they can keep enough history to detect a stall. An expected task failure can be returned as a result, as in the example.

| Option | Default | Behavior |
| --- | --- | --- |
| `interval` | 300 seconds | Delay between queries |
| `timeout` | 3600 seconds | Raises `TimeoutError` when the total time runs out |
| `query_timeout` | 30 seconds | Limits each query. Evaluation uses the time left in the overall timeout. |
| `max_consecutive_failures` | 12 | Retries query `OSError` and subprocess errors. Raises `QueryFailed` at the limit. |

A successful query resets the failure count. Parsing errors and evaluator exceptions propagate immediately. Use `run_command(["deployctl", "status", "api", "--json"])` from `polling` for command queries and parse stdout yourself. It uses no shell, defaults to 30 seconds, inherits stderr, and terminates and reaps the query process on errors or interruption.

`poll` reserves the Unix `SIGALRM/ITIMER_REAL` timer. Call it in the main thread and leave that timer and its handler to `poll`. If Python signals cannot interrupt native code, the service timeout still applies. Keep program output small and child processes in the same process group.

## Wait limits

`--timeout` defaults to one hour. Extend it only if the program can detect failures and stalls in the external task. If an agent needs to reassess a long wait periodically, set up a bounded loop. [Loop](loop.md)

On timeout or cancellation, the service terminates the whole program process group. A timeout saves the output collected so far and triggers delivery under a separate time limit. [Delivery limits](clients.md)

## Results

| Event | Meaning | Next action |
| --- | --- | --- |
| `exited` | Program exited with its original `exit_code` | Read output and verify business state |
| `timeout` | Service deadline elapsed | Inspect task and stopping conditions |
| `start_failed` | Program could not start | Check path, permissions, and environment |
| `interrupted` | Started execution has no confirmed result after restart | Inspect before retrying |
| `watcher_failed` | The watcher could not save or finalize the result | Check the record and any saved log for the last reliable result |

The result records the event ID, exit code, stdout, stderr, and delivery status. Wait keeps up to 64 KiB per stream, sets `output_truncated` if it drops output, and replaces invalid UTF-8. A `watcher_failed` result includes the exception type, representation, and traceback. If Wait can recover an earlier result from disk, it includes it under `durable_result`.

When `show` returns `state: completed`, read the program result to decide whether the external task succeeded. The output is still available if delivery fails. Cancellation does not send a task-completion event. On restart, Wait uses the saved result or records `interrupted` for a program that may have started. Inspect that result before retrying. [Service recovery](waitd.md#persistence-and-recovery)

## Safety

Keep credentials in the environment or configuration and out of arguments, state, output, and notes. Wait saves output as it comes in. Use the original request to decide which retries, restarts, deployments, and other changes are authorized. Check the original event before setting up another wait.
