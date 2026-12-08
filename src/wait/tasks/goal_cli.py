"""Command interface for persisted Goal graphs."""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import cast

from .. import protocol, runtime, storage
from . import goal

RECEIPT_WAIT_SECONDS = 10.0


def print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def parse_input(value: str) -> tuple[str, str]:
    name, separator, source = value.partition("=")
    if not separator or not name.strip() or not source.strip():
        raise argparse.ArgumentTypeError("input must use NAME=DEPENDENCY_ID")
    return name.strip(), source.strip()


def edit_goal(args: argparse.Namespace) -> AbstractContextManager[goal.GoalGraph]:
    return goal.GoalStore(args.state).edit(source=getattr(args, "source", "agent"))


def command_init(args: argparse.Namespace) -> None:
    state = args.state or goal.default_state_path()
    graph = goal.GoalGraph.create(args.objective, args.thread, getattr(args, "client", "codex"))
    store = goal.GoalStore(state)
    store.create(graph)
    print_json({"state_file": os.fspath(store.path), **graph.state})


def command_add(args: argparse.Namespace) -> None:
    inputs = dict(args.input)
    if len(inputs) != len(args.input):
        raise goal.GoalError("input names must be unique")
    with edit_goal(args) as graph:
        before = getattr(args, "before", None)
        graph.add_node(
            args.id,
            args.title,
            args.kind,
            args.depends_on,
            before,
            args.acceptance,
            args.read_only,
            args.write_path,
            inputs,
            args.expects_artifact,
            args.reason,
        )
    print_json({"id": args.id, "status": "pending", "before": before})


def command_edit(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.edit_node(args.id, args.title, args.depends_on, args.acceptance)
    print_json({"id": args.id, "status": "pending"})


def command_ready(args: argparse.Namespace) -> None:
    print_json(goal.GoalStore(args.state).load().ready_nodes())


def command_check(args: argparse.Namespace) -> None:
    issues = goal.GoalStore(args.state).load().lint()
    print_json({
        "ok": not any(issue["severity"] == "error" for issue in issues),
        "issues": issues,
    })


def command_events(args: argparse.Namespace) -> None:
    print_json(goal.GoalStore(args.state).load().events)


def command_start(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.start_node(args.id, args.agent_id, args.dispatch_token)
    print_json({"id": args.id, "status": "running", "agent_id": args.agent_id})


def command_prepare_agent(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        dispatch_token = graph.prepare_agent(args.id)
    print_json({"id": args.id, "status": "dispatching", "dispatch_token": dispatch_token})


def command_abort_agent(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.abort_agent(args.id, args.dispatch_token)
    print_json({"id": args.id, "status": "pending", "dispatch_token": args.dispatch_token})


def prepared_wait_argv(wait: goal.WaitMetadata, state: str, node_id: str) -> list[str]:
    return [
        f"--label={wait['label']}",
        f"--event-note={wait['event_note']}",
        "--client",
        wait["client"],
        "--session",
        wait["thread"],
        "--event-id",
        wait["watch_id"],
        "--goal-state",
        state,
        "--goal-node",
        node_id,
        "--log-file",
        wait["log_file"],
        "--lock-file",
        wait["lock_file"],
        "--startup-file",
        wait["startup_file"],
    ]


def submit_prepared_wait(
    args: argparse.Namespace,
    wait: goal.WaitMetadata,
    state: str,
    program: list[str],
) -> float:
    """Submit the prepared wait to waitd, then verify its startup receipt."""
    def fail(reason: str) -> goal.GoalError:
        try:
            with edit_goal(args) as graph:
                graph.abort_external_wait(args.id, wait["watch_id"])
            outcome = "prepared wait rolled back"
        except goal.GoalError as exc:
            outcome = f"rollback failed: {exc}"
        return goal.GoalError(f"{reason}; {outcome}")

    submit_argv = [*prepared_wait_argv(wait, state, args.id), "--timeout", str(args.timeout)]
    if args.remote:
        submit_argv.extend(["--remote", args.remote])
    submit_argv.extend(["--", *program])
    socket_path = Path(os.environ.get("WAITD_SOCKET", protocol.SOCKET_PATH))
    try:
        response = protocol.request(
            {"operation": "submit", "argv": submit_argv, "cwd": os.getcwd()},
            socket_path,
        )
    except OSError as exc:
        raise fail(f"watcher submission failed: {exc} (socket {socket_path})") from exc
    if not response.get("ok"):
        raise fail(f"watcher submission failed: {response.get('error', 'unknown error')}")
    receipt_path = Path(wait["startup_file"])
    deadline = time.monotonic() + RECEIPT_WAIT_SECONDS
    while not receipt_path.exists():
        if time.monotonic() >= deadline:
            raise fail("watcher startup receipt did not appear")
        time.sleep(0.05)
    try:
        receipt: object = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise fail(f"watcher startup receipt is unreadable: {exc}") from exc
    try:
        return goal.startup_receipt_deadline(receipt, wait, args.id, wait["watch_id"])
    except goal.GoalError as exc:
        raise fail(str(exc)) from exc


def command_wait(args: argparse.Namespace) -> None:
    state_path = storage.absolute_path(args.state)
    base = state_path.parent / f"{state_path.stem}-{uuid.uuid4().hex[:8]}"
    log_file = args.log_file or str(base.with_name(base.name + ".watch.json"))
    lock_file = args.lock_file or str(base.with_name(base.name + ".watch.lock"))
    startup_file = args.startup_file or str(base.with_name(base.name + ".started.json"))
    goal.require_distinct_paths(
        state=args.state,
        log_file=log_file,
        lock_file=lock_file,
        startup_file=startup_file,
    )
    with edit_goal(args) as graph:
        watch_id = graph.prepare_external_wait(
            args.id,
            args.label,
            args.event_note,
            log_file,
            lock_file,
            startup_file,
        )
        wait = cast(goal.WaitMetadata, graph.get_node(args.id)["wait"])
    state = str(state_path)
    program = list(args.program or [])
    if program and program[0] == "--":
        program = program[1:]
    result: dict[str, object] = {
        "id": args.id,
        "status": "running",
        "wait": "prepared",
        "watch_id": watch_id,
        "state": state,
        "log_file": wait["log_file"],
        "lock_file": wait["lock_file"],
        "startup_file": wait["startup_file"],
    }
    if program:
        result["submitted"] = True
        result["receipt"] = "verified"
        result["activation_deadline"] = submit_prepared_wait(args, wait, state, program)
    else:
        result["start_argv"] = prepared_wait_argv(wait, state, args.id)
    print_json(result)


def command_activate_wait(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.activate_external_wait(args.id, args.watch_id)
    print_json({"id": args.id, "status": "waiting", "watch_id": args.watch_id})


def command_abort_wait(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.abort_external_wait(args.id, args.watch_id)
    print_json({"id": args.id, "status": "running", "watch_id": args.watch_id})


def command_wake(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        status, duplicate = graph.wake_node(args.id, args.event_id, args.event, args.external_status)
    print_json({"id": args.id, "status": status, "event": args.event, "duplicate": duplicate})


def command_complete(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.complete_node(args.id, args.summary, args.artifact)
    print_json({"id": args.id, "status": "completed"})


def command_fail(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.fail_node(args.id, args.summary)
    print_json({"id": args.id, "status": "failed"})


def command_retry(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.retry_node(args.id)
    print_json({"id": args.id, "status": "pending"})


def command_verify(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.verify(args.summary, args.check)
    print_json({"status": "open", "activity": "verified"})


def command_pause(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.pause()
    print_json({"status": "paused"})


def command_resume(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.resume()
    print_json({"status": "open"})


def command_cancel(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.cancel()
    print_json({"status": "cancelled"})


def command_finish(args: argparse.Namespace) -> None:
    with edit_goal(args) as graph:
        graph.finish(args.summary)
    print_json({"status": "completed"})


def command_show(args: argparse.Namespace) -> None:
    graph = goal.GoalStore(args.state).load()
    print_json({**graph.state, "activity": graph.activity()})


def add_state_argument(command: argparse.ArgumentParser, *, required: bool = True) -> None:
    command.add_argument(
        "--state",
        type=Path,
        required=required,
        help="Goal JSON path; init defaults to a per-project path under /tmp/.wait-goal",
    )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Persist and validate an event-driven wait-goal dependency graph.")
    commands = result.add_subparsers(dest="command", required=True)

    def state_command(
        name: str,
        handler: Callable[[argparse.Namespace], None],
        *,
        help: str | None = None,
        state_required: bool = True,
    ) -> argparse.ArgumentParser:
        options = {"help": help} if help is not None else {}
        command = commands.add_parser(name, **options)
        add_state_argument(command, required=state_required)
        command.add_argument("--source", choices=("agent", "user"), default="agent")
        command.set_defaults(handler=handler)
        return command

    init = state_command("init", command_init, help="Create a new goal state", state_required=False)
    init.add_argument("--objective", required=True)
    init.add_argument("--client", choices=sorted(runtime.CLIENTS), default="codex")
    init.add_argument(
        "--session",
        "--thread",
        dest="thread",
        help="Agent session ID used by external watchers; --thread is a compatibility alias",
    )

    add = state_command("add", command_add, help="Add a node and optionally insert it before a pending node")
    add.add_argument("--id", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--kind", choices=sorted(goal.NODE_KINDS), default="local")
    add.add_argument("--depends-on", action="append", default=[])
    add.add_argument("--before", help="Make a pending node depend on this new node")
    add.add_argument("--acceptance", action="append", default=[])
    access = add.add_mutually_exclusive_group()
    access.add_argument(
        "--read-only",
        action="store_true",
        help="Declare that the node does not write workspace files",
    )
    access.add_argument("--write-path", action="append", default=[])
    add.add_argument(
        "--input",
        action="append",
        type=parse_input,
        default=[],
        metavar="NAME=DEPENDENCY_ID",
    )
    add.add_argument("--expects-artifact", action="append", default=[])
    add.add_argument("--reason", help="Why this node was added to the graph")

    edit = state_command("edit", command_edit, help="Edit a pending node")
    edit.add_argument("--id", required=True)
    edit.add_argument("--title", required=True)
    edit.add_argument("--depends-on", action="append", default=[])
    edit.add_argument("--acceptance", action="append", default=[])

    state_command("ready", command_ready, help="List nodes whose dependencies are complete")

    state_command("check", command_check, help="Report graph and scheduling issues")

    state_command("events", command_events, help="Print the append-only event history")

    prepare_agent = state_command("prepare-agent", command_prepare_agent, help="Reserve an agent node before dispatch")
    prepare_agent.add_argument("--id", required=True)

    abort_agent = state_command("abort-agent", command_abort_agent, help="Release an unassigned agent dispatch")
    abort_agent.add_argument("--id", required=True)
    abort_agent.add_argument("--dispatch-token", required=True)

    start = state_command("start", command_start, help="Mark a local/external node running or attach a prepared agent")
    start.add_argument("--id", required=True)
    start.add_argument("--agent-id", help="Runtime child-agent ID; required for agent nodes")
    start.add_argument("--dispatch-token", help="Token returned by prepare-agent; required for agent nodes")

    wait = state_command("wait", command_wait, help="Prepare an external wait before watcher startup")
    wait.add_argument("--id", required=True)
    wait.add_argument("--label", required=True)
    wait.add_argument("--event-note", type=runtime.single_line_note, required=True)
    wait.add_argument("--log-file", help="Override the generated watcher log path")
    wait.add_argument("--lock-file", help="Override the generated watcher lock path")
    wait.add_argument("--startup-file", help="Override the generated startup receipt path")
    wait.add_argument("--timeout", type=runtime.positive_number, default=runtime.DEFAULT_WAIT_TIMEOUT)
    wait.add_argument("--remote", help="Codex app-server endpoint passed through to the watcher")
    wait.add_argument(
        "program",
        nargs=argparse.REMAINDER,
        metavar="ARGV",
        help="Waiting program after --; submit the watcher to waitd automatically",
    )

    activate_wait = state_command("activate-wait", command_activate_wait, help="Activate a prepared wait after watcher startup")
    activate_wait.add_argument("--id", required=True)
    activate_wait.add_argument("--watch-id", required=True)

    abort_wait = state_command("abort-wait", command_abort_wait, help="Invalidate a prepared or active external wait")
    abort_wait.add_argument("--id", required=True)
    abort_wait.add_argument("--watch-id", required=True)

    wake = state_command("wake", command_wake, help="Record an idempotent watcher event")
    wake.add_argument("--id", required=True)
    wake.add_argument("--event-id", required=True)
    wake.add_argument("--event", choices=sorted(goal.WAIT_EVENTS), required=True)
    wake.add_argument("--external-status")

    complete = state_command("complete", command_complete, help="Complete a verified running node")
    complete.add_argument("--id", required=True)
    complete.add_argument("--summary", required=True)
    complete.add_argument("--artifact", action="append", default=[])

    fail = state_command("fail", command_fail, help="Fail a node")
    fail.add_argument("--id", required=True)
    fail.add_argument("--summary", required=True)

    retry = state_command("retry", command_retry, help="Reset a failed node and archive its attempt")
    retry.add_argument("--id", required=True)

    verify = state_command("verify", command_verify, help="Record objective-level verification")
    verify.add_argument("--summary", required=True)
    verify.add_argument("--check", action="append", required=True)

    for name, handler in (
        ("pause", command_pause),
        ("resume", command_resume),
        ("cancel", command_cancel),
    ):
        state_command(name, handler)

    finish = state_command("finish", command_finish, help="Complete an objectively verified goal")
    finish.add_argument("--summary", required=True)

    state_command("show", command_show, help="Print state with derived activity")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    command_parser = parser()
    arguments = command_parser.parse_args(argv)
    try:
        arguments.handler(arguments)
    except goal.GoalError as exc:
        command_parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
