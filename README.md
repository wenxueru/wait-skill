<p align="center">
  <img src="assets/brand/logo.svg" alt="Wait">
</p>

<p align="center">
  Let your agent pick up where it left off when a job finishes, a service is ready, or a timer expires.
</p>

<p align="center">
  <a href="#install">Install</a> · <a href="#usage">Usage</a> · <a href="docs/dashboard.md">Dashboard docs</a> · <a href="README.zh-CN.md">简体中文</a>
</p>

![Example release dashboard showing the checkpoint wait and its dependent evaluation](assets/dashboard-demo.png)

## Install

Install Wait on the machine that will run the checks. It needs Python 3.11 or later and pip.

If you're upgrading a running installation, let its active waits finish and stop the old daemon before replacing the files. [Service lifecycle](docs/waitd.md#service-lifecycle)

### From skills.sh

This command requires Node.js.

```sh
npx skills add wenxueru/wait-skill --skill wait
```

Then open a new session and ask your agent to set up Wait. You can also set up [the Python environment](#python-setup) yourself.

### From GitHub

```sh
git clone https://github.com/wenxueru/wait-skill.git /path/to/wait-skill
python /path/to/wait-skill/src/install_skill.py
```

- Use the same Python to install and run Wait. The installer puts the pinned libraries inside the skill directory.
- The default destination is `${CODEX_HOME:-~/.codex}/skills/wait`. To install for another client, pass `--destination /path/to/client/skills/wait`.
- The installer replaces the packaged files in place and removes the old nested skills and their `wait-goal` or `wait-loop` symlinks. Reload the client after installation.

### Python setup

Use this setup on macOS or Linux if a skill manager or plugin supplied the skill files. Set `WAIT_SKILL_DIR` to the installed directory containing `SKILL.md`.

```sh
WAIT_SKILL_DIR=/path/to/installed/wait
python3 -m venv "$HOME/.cache/wait-skill/venv"
"$HOME/.cache/wait-skill/venv/bin/python" -m pip install -r "$WAIT_SKILL_DIR/src/requirements.txt"
```

Use the virtual environment's Python to run `src/waitctl.py`. For Codex to resume automatically, check its [app-server connection](docs/clients.md#codex).

## Usage

| Mode | Use it for |
| --- | --- |
| [Wait](docs/wait.md) | Resume when an external condition is met |
| [Loop](docs/loop.md) | Repeat a check or task on a schedule, up to a limit |
| [Goal](docs/goal.md) | Track dependencies, progress, and what counts as done across turns |

```text
$wait Wait for deployment/api to become Ready. Stop if it becomes Failed.

$wait loop Every 10 minutes for 2 hours: inspect deployment/api and report changes.

$wait goal Ship the API. Track implementation and testing separately. Finish when tests and health checks pass.
```

`waitd` runs the check while the agent is idle. When the check finishes, the agent confirms the event and usually hands follow-up to a subagent if one is available. [How work resumes](SKILL.md#resume-messages)

## Dashboard

The dashboard opens to the session that owns the tasks. Run this from that session if you installed to `~/.codex/skills/wait`. For other installations, use your skill path and Python interpreter.

```sh
python ~/.codex/skills/wait/src/waitctl.py dashboard --session "$CODEX_THREAD_ID"
```

- Open the task that needs attention from the session summary. Completed and cancelled tasks are in **History**.
- Filter by status, sort by duration, and inspect dependencies or loop history.
- Switch language or theme in **Settings**. The default is English and light mode.

Task commands also return a session-specific `dashboard_url`. [Dashboard controls and remote access](docs/dashboard.md)

## Event delivery

- **Codex** receives events in the original session. Wait groups pending events into one message up to the session’s subagent limit. If the app-server goes offline, Wait saves pending events on disk and retries when it reconnects. [Codex delivery](docs/clients.md#delivery-and-recovery)
- **Claude Code** receives the event through a background `follow --brief` task in the original conversation. [Claude Code setup](docs/clients.md#claude-code)

Use read-only waiting programs with a deadline. Store credentials in the environment.

## Development

`aiohttp` serves the dashboard and `websockets` carries Codex RPC. The browser uses [bundled modules](assets/vendor/README.md). Frontend development requires Node.js.

| Location | Responsibility |
| --- | --- |
| `src/` | CLI, worker dispatch, installer, and the polling API |
| `src/wait/tasks/` | Goal graph and commands, Loop state and commands |
| `src/wait/service/` | Watcher lifecycle, subprocesses, and wake delivery |
| `src/wait/clients/` | Client delivery adapters |
| `src/wait/dashboard/` | Dashboard HTTP API, task views, layout, and controls |
| `runtime.py`, `protocol.py`, `storage.py` under `src/wait/` | Watch configuration, Unix socket protocol, and state persistence |
| `tests/` | Tests by component. `dashboard/` covers HTTP and browser modules. `integration/` covers the service, installation, and docs. |

```mermaid
classDiagram
  WaitDaemon *-- StateCommandRunner
  WaitDaemon *-- WakeDelivery
  Dashboard --> WaitDaemon : reads and actions
  GoalStore --> GoalGraph : loads
  LoopStore --> LoopState : loads
```

From the repository root, run the checks in your Python development environment.

```sh
python -m pip install -r src/requirements.txt
python -m unittest discover -s tests -t . -v
npm test
python /path/to/skill-creator/scripts/quick_validate.py .
```

### Desktop plugin package

Run `python -m scripts.package_plugin` from the repository root to build the desktop plugin ZIP in `dist/`.

## Related work

`$wait goal` was implemented independently and draws on ideas from these projects.

- MACU uses a central scheduler, adjusts dependencies as work progresses, limits parallel dispatch, and keeps a record of the graph's history. [Paper](https://arxiv.org/abs/2606.01533) · [Code](https://github.com/kohjingyu/multi-agent-computer-use)
- DynTaskMAS dispatches tasks once their dependencies are ready and passes along the relevant context. In `$wait goal`, the main agent relays those messages. [Paper](https://arxiv.org/abs/2503.07675)
- Atomic Task Graph specifies each node's inputs and artifacts, appends events to the history, and keeps a record of retry attempts. [Paper](https://arxiv.org/abs/2607.01942)

## License

[Apache License 2.0](LICENSE) · [Copyright notice](NOTICE) · [Bundled dependency notices](assets/vendor/README.md)
