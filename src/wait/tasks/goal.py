#!/usr/bin/env python3
"""Persist and validate an event-driven wait-goal dependency graph."""

from __future__ import annotations

import argparse
import copy
import fcntl
import json
import math
import os
import re
import time
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from .. import runtime, storage


class WaitMetadata(TypedDict):
    label: str
    client: str
    thread: str
    log_file: str
    lock_file: str
    startup_file: str
    since: str
    watch_id: str
    phase: str
    event_note: NotRequired[str]


class WatchEvent(TypedDict):
    event_id: str
    event: str
    status: str | None
    at: str


class AgentAssignment(TypedDict):
    phase: str
    dispatch_token: str
    prepared_at: str
    agent_id: NotRequired[str]
    assigned_at: NotRequired[str]


class NodeAttempt(TypedDict):
    outcome: str
    result: str
    failed_at: str
    started_at: NotRequired[str]
    assignment: NotRequired[AgentAssignment]
    last_event: NotRequired[WatchEvent]


class Verification(TypedDict):
    summary: str
    checks: list[str]
    verified_at: str


class GoalEvent(TypedDict):
    seq: int
    at: str
    operation: str
    source: NotRequired[str]
    node_id: NotRequired[str]
    details: NotRequired[dict[str, object]]


class GoalNode(TypedDict):
    title: str
    kind: str
    depends_on: list[str]
    status: str
    acceptance: list[str]
    read_only: bool
    write_paths: list[str]
    inputs: dict[str, str]
    expected_artifacts: list[str]
    artifacts: list[str]
    result: str | None
    wait: WaitMetadata | None
    last_event: WatchEvent | None
    assignment: AgentAssignment | None
    attempts: list[NodeAttempt]
    started_at: NotRequired[str]
    completed_at: NotRequired[str]
    failed_at: NotRequired[str]


class ReadyNode(GoalNode):
    id: str


class GoalState(TypedDict):
    objective: str
    status: str
    client: str
    thread: str | None
    verification: Verification | None
    created_at: str
    updated_at: str
    nodes: dict[str, GoalNode]
    events: list[GoalEvent]
    result: NotRequired[str]
    completed_at: NotRequired[str]


# Constants

NODE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
NODE_KINDS = {"agent", "local", "external"}
NODE_STATUSES = {"pending", "dispatching", "running", "waiting", "completed", "failed", "cancelled"}
GOAL_STATUSES = {"open", "paused", "completed", "cancelled"}
WAIT_EVENTS = {"exited", "start_failed", "interrupted", "ready", "terminal", "timeout", "query_failed", "watcher_failed"}
WAIT_PHASES = {"prepared", "active"}
CLIENTS = runtime.CLIENTS
DEFAULT_STATE_ROOT = Path("/tmp/.wait-goal")

# Domain errors


class GoalError(storage.StateError):
    """Raised when a graph operation would create invalid state."""


# Shared helpers used by both the graph and the CLI layer


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def default_state_path(start: Path | None = None) -> Path:
    return storage.project_state_path(DEFAULT_STATE_ROOT, "goal", start)


def require_distinct_paths(**paths: str | Path) -> None:
    seen: dict[Path, str] = {}
    for name, path in paths.items():
        canonical = storage.canonical_path(path)
        if previous := seen.get(canonical):
            raise GoalError(f"{name} must differ from {previous}")
        seen[canonical] = name


def require_string(value: object, label: str, *, allow_none: bool = False) -> None:
    if allow_none and value is None:
        return
    if not isinstance(value, str) or not value.strip():
        raise GoalError(f"{label} must be a non-empty string")


def require_string_list(value: object, label: str, *, nonempty: bool = False) -> None:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise GoalError(f"{label} must be a list of non-empty strings")
    if nonempty and not value:
        raise GoalError(f"{label} must not be empty")


def require_fields(value: Mapping[str, object], label: str, fields: Sequence[str]) -> None:
    missing = [field for field in fields if field not in value]
    if missing:
        raise GoalError(f"{label} has missing fields: {missing}")


def require_string_map(value: object, label: str) -> None:
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or not key.strip() or not isinstance(item, str) or not item.strip()
        for key, item in value.items()
    ):
        raise GoalError(f"{label} must be an object of non-empty strings")


def validate_watch_event(event: object, label: str) -> None:
    if event is None:
        return
    if not isinstance(event, dict):
        raise GoalError(f"{label} has invalid last_event")
    event_name = event.get("event")
    if not isinstance(event_name, str) or event_name not in WAIT_EVENTS:
        raise GoalError(f"{label} has invalid last_event")
    require_string(event.get("event_id"), f"{label} last_event.event_id")
    require_string(event.get("at"), f"{label} last_event.at")
    require_string(event.get("status"), f"{label} last_event.status", allow_none=True)


def paths_overlap(first: str, second: str) -> bool:
    """Conservatively compare lexical paths across common filesystem semantics."""
    first_path = Path(os.path.normpath(first).casefold())
    second_path = Path(os.path.normpath(second).casefold())
    if first_path.is_absolute() != second_path.is_absolute():
        return True
    return first_path == second_path or first_path in second_path.parents or second_path in first_path.parents


def lock_is_held(path: Path) -> bool:
    """Return whether another process currently owns an advisory file lock."""
    try:
        lock = path.open("r", encoding="utf-8")
    except OSError:
        return False
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lock, fcntl.LOCK_UN)
        return False
    finally:
        lock.close()


def startup_receipt_deadline(
    receipt: object,
    wait: WaitMetadata,
    node_id: str,
    watch_id: str,
) -> float:
    """Validate watcher identity and return its finite activation deadline."""
    if not isinstance(receipt, dict):
        raise GoalError("watcher startup receipt does not match the prepared wait")
    deadline = receipt.get("activation_deadline")
    matches = (
        receipt.get("event") == "watcher_started"
        and receipt.get("event_id") == watch_id
        and receipt.get("goal_node") == node_id
        and receipt.get("client", "codex") == wait.get("client", "codex")
        and receipt.get("thread") == wait["thread"]
        and receipt.get("log_file") == wait["log_file"]
        and receipt.get("lock_file") == wait["lock_file"]
    )
    valid_deadline = isinstance(deadline, (int, float)) and not isinstance(deadline, bool) and math.isfinite(deadline)
    if not matches or not valid_deadline:
        raise GoalError("watcher startup receipt does not match the prepared wait")
    return float(deadline)


# Graph logic: in-memory operations on one goal's state, independent of storage


class GoalGraph:
    """Validated goal state and dependency-graph operations."""

    def __init__(self, state: object) -> None:
        if not isinstance(state, dict):
            raise GoalError("state must be a JSON object")
        if "version" in state:
            raise GoalError("state must not contain a version field")
        state.setdefault("client", "codex")
        self.state = cast(GoalState, state)

    @classmethod
    def create(cls, objective: str, thread: str | None, client: str = "codex") -> GoalGraph:
        now = utc_now()
        state: GoalState = {
            "objective": objective,
            "status": "open",
            "client": client,
            "thread": thread,
            "verification": None,
            "created_at": now,
            "updated_at": now,
            "nodes": {},
            "events": [],
        }
        graph = cls(state)
        graph.record_event("init")
        graph.validate()
        return graph

    @property
    def nodes(self) -> dict[str, GoalNode]:
        nodes = self.state.get("nodes")
        if not isinstance(nodes, dict):
            raise GoalError("nodes must be an object")
        return cast(dict[str, GoalNode], nodes)

    @property
    def events(self) -> list[GoalEvent]:
        events = self.state.get("events")
        if not isinstance(events, list):
            raise GoalError("events must be a list")
        return cast(list[GoalEvent], events)

    def record_event(
        self,
        operation: str,
        *,
        node_id: str | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        event: GoalEvent = {
            "seq": len(self.events) + 1,
            "at": utc_now(),
            "operation": operation,
        }
        if node_id is not None:
            event["node_id"] = node_id
        if details:
            event["details"] = details
        self.events.append(event)

    @staticmethod
    def validate_wait(node_id: str, node: GoalNode) -> None:
        wait = node.get("wait")
        if wait is not None:
            if node["kind"] != "external":
                raise GoalError(f"node {node_id!r} with wait metadata must be external")
            if not isinstance(wait, dict):
                raise GoalError(f"node {node_id!r} wait metadata must be an object")
            for field in (
                "label",
                "thread",
                "log_file",
                "lock_file",
                "startup_file",
                "since",
                "watch_id",
            ):
                require_string(wait.get(field), f"node {node_id!r} wait.{field}")
            if wait.get("client", "codex") not in CLIENTS:
                raise GoalError(f"node {node_id!r} has invalid wait client")
            event_note = wait.get("event_note")
            if event_note is not None:
                try:
                    runtime.single_line_note(event_note)
                except (argparse.ArgumentTypeError, AttributeError) as exc:
                    raise GoalError(f"node {node_id!r} has invalid wait event_note") from exc
            phase = wait.get("phase")
            if not isinstance(phase, str) or phase not in WAIT_PHASES:
                raise GoalError(f"node {node_id!r} has invalid wait phase")
            expected_status = "running" if phase == "prepared" else "waiting"
            if node["status"] != expected_status:
                raise GoalError(f"node {node_id!r} in wait phase {phase!r} must be {expected_status}")
        elif node["status"] == "waiting":
            raise GoalError(f"waiting node {node_id!r} must contain wait metadata")

        validate_watch_event(node.get("last_event"), f"node {node_id!r}")

    def validate_verification(self) -> None:
        verification = self.state.get("verification")
        if verification is None:
            return
        if not isinstance(verification, dict):
            raise GoalError("verification must be an object or null")
        require_string(verification.get("summary"), "verification.summary")
        require_string_list(verification.get("checks"), "verification.checks", nonempty=True)
        require_string(verification.get("verified_at"), "verification.verified_at")
        nodes = self.state.get("nodes")
        if (
            not isinstance(nodes, dict)
            or not nodes
            or any(not isinstance(node, dict) or node.get("status") != "completed" for node in nodes.values())
        ):
            raise GoalError("verification requires every node to be completed")

    def validate(self) -> None:
        require_fields(
            self.state,
            "state",
            (
                "objective",
                "status",
                "client",
                "thread",
                "verification",
                "created_at",
                "updated_at",
                "nodes",
                "events",
            ),
        )
        require_string(self.state.get("objective"), "objective")
        goal_status = self.state.get("status")
        if not isinstance(goal_status, str) or goal_status not in GOAL_STATUSES:
            raise GoalError("invalid goal status")
        client = self.state.get("client")
        if not isinstance(client, str) or client not in CLIENTS:
            raise GoalError("invalid client")
        require_string(self.state.get("thread"), "thread", allow_none=True)
        require_string(self.state.get("created_at"), "created_at")
        require_string(self.state.get("updated_at"), "updated_at")
        if "result" in self.state:
            require_string(self.state["result"], "result")
        if "completed_at" in self.state:
            require_string(self.state["completed_at"], "completed_at")

        nodes = self.nodes
        for node_id, node in nodes.items():
            self._validate_node(node_id, node, nodes)

        self._validate_events()
        self.validate_verification()
        if self.state["status"] == "completed":
            if self.state.get("verification") is None:
                raise GoalError("completed goal must contain verification")
            require_string(self.state.get("result"), "completed goal result")
            require_string(self.state.get("completed_at"), "completed goal completed_at")
        elif "result" in self.state or "completed_at" in self.state:
            raise GoalError("only a completed goal may contain result or completed_at")
        self._validate_acyclic()

    def _validate_node(
        self,
        node_id: object,
        node: object,
        nodes: dict[str, GoalNode],
    ) -> None:
        if not isinstance(node_id, str) or not NODE_ID.fullmatch(node_id):
            raise GoalError(f"invalid node id: {node_id!r}")
        if not isinstance(node, dict):
            raise GoalError(f"node {node_id!r} must be an object")
        node = cast(GoalNode, node)
        require_fields(
            node,
            f"node {node_id!r}",
            (
                "title",
                "kind",
                "depends_on",
                "status",
                "acceptance",
                "read_only",
                "write_paths",
                "inputs",
                "expected_artifacts",
                "artifacts",
                "result",
                "wait",
                "last_event",
                "assignment",
                "attempts",
            ),
        )
        require_string(node.get("title"), f"node {node_id!r} title")
        kind = node.get("kind")
        if not isinstance(kind, str) or kind not in NODE_KINDS:
            raise GoalError(f"node {node_id!r} has invalid kind")
        status_value = node.get("status")
        if not isinstance(status_value, str) or status_value not in NODE_STATUSES:
            raise GoalError(f"node {node_id!r} has invalid status")
        require_string_list(node.get("depends_on"), f"node {node_id!r} depends_on")
        require_string_list(node.get("acceptance"), f"node {node_id!r} acceptance")
        if not isinstance(node.get("read_only"), bool):
            raise GoalError(f"node {node_id!r} read_only must be a boolean")
        require_string_list(node.get("write_paths"), f"node {node_id!r} write_paths")
        if node["read_only"] and node["write_paths"]:
            raise GoalError(f"read-only node {node_id!r} must not declare write paths")
        require_string_map(node.get("inputs"), f"node {node_id!r} inputs")
        require_string_list(node.get("expected_artifacts"), f"node {node_id!r} expected_artifacts")
        require_string_list(node.get("artifacts"), f"node {node_id!r} artifacts")
        require_string(node.get("result"), f"node {node_id!r} result", allow_none=True)
        self._validate_node_lifecycle(node_id, node)
        self._validate_node_assignment(node_id, node)
        attempts = node.get("attempts")
        if not isinstance(attempts, list):
            raise GoalError(f"node {node_id!r} attempts must be a list")
        for index, attempt in enumerate(attempts):
            self._validate_attempt(node_id, index, attempt)
        missing = [item for item in node["depends_on"] if item not in nodes]
        if missing:
            raise GoalError(f"node {node_id!r} has missing dependencies: {missing}")
        invalid_inputs = {name: source for name, source in node["inputs"].items() if source not in node["depends_on"]}
        if invalid_inputs:
            raise GoalError(f"node {node_id!r} inputs must reference direct dependencies: {invalid_inputs}")
        self.validate_wait(node_id, node)

    def _validate_node_lifecycle(self, node_id: str, node: GoalNode) -> None:
        for field in ("started_at", "completed_at", "failed_at"):
            if field in node:
                require_string(node[field], f"node {node_id!r} {field}")
        status = node["status"]
        if status in {"running", "waiting", "completed"}:
            require_string(node.get("started_at"), f"node {node_id!r} started_at")
        elif status in {"pending", "dispatching"} and "started_at" in node:
            raise GoalError(f"unstarted node {node_id!r} must not contain started_at")
        if status == "dispatching" and node["kind"] != "agent":
            raise GoalError(f"dispatching node {node_id!r} must be an agent")
        if status == "completed":
            require_string(node.get("result"), f"completed node {node_id!r} result")
            require_string(node.get("completed_at"), f"completed node {node_id!r} completed_at")
            missing_artifacts = self._missing_artifacts(node, node["artifacts"])
            if missing_artifacts:
                raise GoalError(f"completed node {node_id!r} has missing artifacts: {missing_artifacts}")
        elif "completed_at" in node:
            raise GoalError(f"only a completed node may contain completed_at: {node_id!r}")
        elif node["artifacts"]:
            raise GoalError(f"only a completed node may contain artifacts: {node_id!r}")
        if status == "failed":
            require_string(node.get("result"), f"failed node {node_id!r} result")
            require_string(node.get("failed_at"), f"failed node {node_id!r} failed_at")
        elif status != "completed" and node.get("result") is not None:
            raise GoalError(f"active or cancelled node {node_id!r} must not contain result")
        if status != "failed" and "failed_at" in node:
            raise GoalError(f"only a failed node may contain failed_at: {node_id!r}")

    @staticmethod
    def _validate_node_assignment(node_id: str, node: GoalNode) -> None:
        assignment = node.get("assignment")
        assignment_phase = None
        if assignment is not None:
            if not isinstance(assignment, dict):
                raise GoalError(f"node {node_id!r} assignment must be an object or null")
            if node["kind"] != "agent":
                raise GoalError(f"non-agent node {node_id!r} must not have an assignment")
            phase = assignment.get("phase")
            if not isinstance(phase, str) or phase not in {"prepared", "active"}:
                raise GoalError(f"node {node_id!r} assignment has invalid phase")
            assignment_phase = phase
            require_string(assignment.get("dispatch_token"), f"node {node_id!r} assignment.dispatch_token")
            require_string(assignment.get("prepared_at"), f"node {node_id!r} assignment.prepared_at")
            if phase == "active":
                require_string(assignment.get("agent_id"), f"node {node_id!r} assignment.agent_id")
                require_string(assignment.get("assigned_at"), f"node {node_id!r} assignment.assigned_at")
            elif "agent_id" in assignment or "assigned_at" in assignment:
                raise GoalError(f"prepared assignment for node {node_id!r} must not contain an agent ID")
        if node["kind"] == "agent":
            if node["status"] == "dispatching" or (node["status"] == "cancelled" and assignment_phase == "prepared"):
                expected_phase = "prepared"
            elif "started_at" in node:
                expected_phase = "active"
            else:
                expected_phase = None
            if assignment_phase != expected_phase:
                raise GoalError(f"agent node {node_id!r} assignment does not match its status")

    def _validate_events(self) -> None:
        first_event = self.events[0] if self.events else None
        if not isinstance(first_event, dict) or first_event.get("operation") != "init":
            raise GoalError("events must begin with init")
        for expected_seq, event in enumerate(self.events, start=1):
            label = f"event {expected_seq}"
            if not isinstance(event, dict):
                raise GoalError(f"{label} must be an object")
            require_fields(event, label, ("seq", "at", "operation"))
            if event.get("seq") != expected_seq:
                raise GoalError(f"{label} has non-contiguous sequence")
            require_string(event.get("at"), f"{label} at")
            require_string(event.get("operation"), f"{label} operation")
            if "node_id" in event:
                require_string(event["node_id"], f"{label} node_id")
            if "details" in event and not isinstance(event["details"], dict):
                raise GoalError(f"{label} details must be an object")

    @staticmethod
    def _validate_attempt(node_id: str, index: int, attempt: object) -> None:
        label = f"node {node_id!r} attempt {index}"
        if not isinstance(attempt, dict):
            raise GoalError(f"{label} must be an object")
        require_fields(attempt, label, ("outcome", "result", "failed_at"))
        if attempt.get("outcome") != "failed":
            raise GoalError(f"{label} has invalid outcome")
        require_string(attempt.get("result"), f"{label} result")
        require_string(attempt.get("failed_at"), f"{label} failed_at")
        if "started_at" in attempt:
            require_string(attempt["started_at"], f"{label} started_at")
        assignment = attempt.get("assignment")
        if assignment is not None:
            if not isinstance(assignment, dict):
                raise GoalError(f"{label} assignment must be an object")
            require_string(assignment.get("agent_id"), f"{label} assignment.agent_id")
            require_string(assignment.get("assigned_at"), f"{label} assignment.assigned_at")
        validate_watch_event(attempt.get("last_event"), label)

    def _validate_acyclic(self) -> None:
        try:
            TopologicalSorter({node_id: node["depends_on"] for node_id, node in self.nodes.items()}).prepare()
        except CycleError as exc:
            raise GoalError(f"dependency cycle includes {exc.args[1][0]!r}") from exc

    def get_node(self, node_id: str) -> GoalNode:
        try:
            return self.nodes[node_id]
        except KeyError as exc:
            raise GoalError(f"unknown node: {node_id}") from exc

    @staticmethod
    def node_is_ready(node: GoalNode, nodes: dict[str, GoalNode]) -> bool:
        return node["status"] == "pending" and all(
            nodes[dependency]["status"] == "completed" for dependency in node["depends_on"]
        )

    def _raw_ready_nodes(self) -> list[ReadyNode]:
        nodes = self.nodes
        return [cast(ReadyNode, {**node, "id": node_id}) for node_id, node in nodes.items() if self.node_is_ready(node, nodes)]

    def _nodes_with_status(self, *statuses: str) -> dict[str, GoalNode]:
        return {node_id: node for node_id, node in self.nodes.items() if node["status"] in statuses}

    def orphaned_wait_ids(self) -> list[str]:
        """Return waiting nodes whose watcher no longer owns its lock."""
        return [
            node_id
            for node_id, node in self._nodes_with_status("waiting").items()
            if not lock_is_held(Path(cast(WaitMetadata, node["wait"])["lock_file"]))
        ]

    @staticmethod
    def nodes_conflict(first: GoalNode, second: GoalNode) -> bool:
        if first["read_only"] or second["read_only"]:
            return False
        if not first["write_paths"] or not second["write_paths"]:
            return True
        return any(
            paths_overlap(first_path, second_path)
            for first_path in first["write_paths"]
            for second_path in second["write_paths"]
        )

    @classmethod
    def _conflicting_node_ids(cls, node: GoalNode, others: Mapping[str, GoalNode]) -> list[str]:
        return [node_id for node_id, other in others.items() if cls.nodes_conflict(node, other)]

    @staticmethod
    def _missing_artifacts(node: GoalNode, artifacts: Sequence[str]) -> list[str]:
        return sorted(set(node["expected_artifacts"]) - set(artifacts))

    def ready_nodes(self) -> list[ReadyNode]:
        if self.state["status"] != "open" or self._nodes_with_status("dispatching"):
            return []
        active = self._nodes_with_status("running", "waiting")
        selected: dict[str, ReadyNode] = {}
        for candidate in self._raw_ready_nodes():
            if self._conflicting_node_ids(candidate, active) or self._conflicting_node_ids(candidate, selected):
                continue
            selected[candidate["id"]] = candidate
        return list(selected.values())

    def lint(self) -> list[dict[str, object]]:
        issues: list[dict[str, object]] = []
        ready = self._raw_ready_nodes() if self.state["status"] == "open" else []
        active = self._nodes_with_status("dispatching", "running", "waiting")
        earlier: dict[str, GoalNode] = {}
        for node in ready:
            conflicting = [
                *self._conflicting_node_ids(node, active),
                *self._conflicting_node_ids(node, earlier),
            ]
            if conflicting:
                issues.append({
                    "code": "write_path_conflict",
                    "severity": "warning",
                    "node_id": node["id"],
                    "conflicts_with": conflicting,
                    "message": "node is ready but must not run concurrently",
                })
            earlier[node["id"]] = node
        for node_id, node in self.nodes.items():
            if not node["read_only"] and not node["write_paths"]:
                issues.append({
                    "code": "unknown_write_scope",
                    "severity": "warning",
                    "node_id": node_id,
                    "message": "empty write scope is conservatively serialized",
                })
            if node["kind"] == "agent" and not node["acceptance"]:
                issues.append({
                    "code": "missing_acceptance",
                    "severity": "warning",
                    "node_id": node_id,
                    "message": "agent node has no acceptance checks",
                })
            blockers = [
                dependency for dependency in node["depends_on"] if self.nodes[dependency]["status"] in {"failed", "cancelled"}
            ]
            if node["status"] == "pending" and blockers:
                issues.append({
                    "code": "terminal_dependency",
                    "severity": "error",
                    "node_id": node_id,
                    "blocked_by": blockers,
                    "message": "pending node cannot become ready",
                })
        for node_id in self.orphaned_wait_ids():
            issues.append({
                "code": "orphaned_wait",
                "severity": "error",
                "node_id": node_id,
                "message": "waiting node no longer has a live watcher",
            })
        return issues

    def activity(self) -> str:
        if self.state["status"] != "open":
            return str(self.state["status"])
        nodes = self.nodes
        statuses = {node["status"] for node in nodes.values()}
        if "dispatching" in statuses:
            return "dispatching"
        if "waiting" in statuses and self.orphaned_wait_ids():
            return "orphaned_wait"
        if self.ready_nodes():
            return "ready"
        if "running" in statuses:
            return "running"
        if "waiting" in statuses:
            return "waiting"
        if statuses == {"completed"}:
            return "verified" if self.state.get("verification") else "awaiting_verification"
        if statuses:
            return "blocked"
        return "idle"

    def edit_node(
        self,
        node_id: str,
        title: str,
        depends_on: list[str],
        acceptance: list[str],
    ) -> None:
        node = self.get_node(node_id)
        if self.state["status"] != "open" or node["status"] != "pending":
            raise GoalError("Only pending nodes in an open goal can be edited")
        node.update(title=title, depends_on=depends_on, acceptance=acceptance)
        self.record_event("edit_node", node_id=node_id)

    def add_node(
        self,
        node_id: str,
        title: str,
        kind: str,
        depends_on: list[str],
        before: str | None,
        acceptance: list[str],
        read_only: bool,
        write_paths: list[str],
        inputs: dict[str, str],
        expected_artifacts: list[str],
        reason: str | None,
    ) -> None:
        if not NODE_ID.fullmatch(node_id):
            raise GoalError("node id must use letters, digits, dot, underscore, or hyphen")
        if self.state["status"] != "open":
            raise GoalError(f"cannot add a node while goal is {self.state['status']}")
        if reason is not None:
            require_string(reason, "reason")
        nodes = self.nodes
        if node_id in nodes:
            raise GoalError(f"node already exists: {node_id}")
        missing = [dependency for dependency in depends_on if dependency not in nodes]
        if missing:
            raise GoalError(f"dependencies must be added first: {missing}")

        target = self.get_node(before) if before else None
        if target is not None and target["status"] != "pending":
            raise GoalError(f"cannot insert before node {before} in {target['status']}")

        dependencies = list(dict.fromkeys(depends_on))
        nodes[node_id] = {
            "title": title,
            "kind": kind,
            "depends_on": dependencies,
            "status": "pending",
            "acceptance": list(dict.fromkeys(acceptance)),
            "read_only": read_only,
            "write_paths": list(dict.fromkeys(write_paths)),
            "inputs": dict(inputs),
            "expected_artifacts": list(dict.fromkeys(expected_artifacts)),
            "artifacts": [],
            "result": None,
            "wait": None,
            "last_event": None,
            "assignment": None,
            "attempts": [],
        }
        if target is not None:
            target["depends_on"] = list(dict.fromkeys([*target["depends_on"], node_id]))
        self.state["verification"] = None
        details: dict[str, object] = {
            "depends_on": dependencies,
            "kind": kind,
        }
        if before is not None:
            details["before"] = before
        if reason is not None:
            details["reason"] = reason
        self.record_event("add_node", node_id=node_id, details=details)

    def prepare_agent(self, node_id: str) -> str:
        if self.state["status"] != "open":
            raise GoalError(f"cannot prepare an agent while goal is {self.state['status']}")
        if dispatching := self._nodes_with_status("dispatching"):
            raise GoalError(f"cannot prepare an agent while dispatch is unresolved: {list(dispatching)}")
        node = self.get_node(node_id)
        if node["kind"] != "agent":
            raise GoalError(f"node {node_id} is {node['kind']}, not agent")
        if not self.node_is_ready(node, self.nodes):
            raise GoalError(f"node {node_id} is not ready")
        active = self._nodes_with_status("running", "waiting")
        conflicts = self._conflicting_node_ids(node, active)
        if conflicts:
            raise GoalError(f"node {node_id} has write-path conflicts with active nodes: {conflicts}")
        dispatch_token = uuid.uuid4().hex
        node["status"] = "dispatching"
        node["assignment"] = {
            "phase": "prepared",
            "dispatch_token": dispatch_token,
            "prepared_at": utc_now(),
        }
        self.record_event("prepare_agent", node_id=node_id, details={"dispatch_token": dispatch_token})
        return dispatch_token

    def start_node(
        self,
        node_id: str,
        agent_id: str | None = None,
        dispatch_token: str | None = None,
    ) -> None:
        if self.state["status"] != "open":
            raise GoalError(f"cannot start a node while goal is {self.state['status']}")
        node = self.get_node(node_id)
        if node["kind"] == "agent":
            if node["status"] != "dispatching":
                raise GoalError(f"agent node {node_id} is not prepared for dispatch")
            assignment = cast(AgentAssignment, node["assignment"])
            require_string(agent_id, "agent_id")
            require_string(dispatch_token, "dispatch_token")
            if assignment["dispatch_token"] != dispatch_token:
                raise GoalError(f"dispatch token {dispatch_token!r} does not match prepared assignment")
            assignment.update({"phase": "active", "agent_id": cast(str, agent_id), "assigned_at": utc_now()})
        else:
            if agent_id is not None or dispatch_token is not None:
                raise GoalError("--agent-id and --dispatch-token are only valid for agent nodes")
            if dispatching := self._nodes_with_status("dispatching"):
                raise GoalError(f"cannot start a node while dispatch is unresolved: {list(dispatching)}")
            if not self.node_is_ready(node, self.nodes):
                raise GoalError(f"node {node_id} is not ready")
            active = self._nodes_with_status("running", "waiting")
            conflicts = self._conflicting_node_ids(node, active)
            if conflicts:
                raise GoalError(f"node {node_id} has write-path conflicts with active nodes: {conflicts}")
        node["status"] = "running"
        node["started_at"] = utc_now()
        self.record_event("start_node", node_id=node_id)

    def abort_agent(self, node_id: str, dispatch_token: str) -> None:
        if self.state["status"] != "open":
            raise GoalError(f"cannot abort an agent dispatch while goal is {self.state['status']}")
        node = self.get_node(node_id)
        if node["kind"] != "agent" or node["status"] != "dispatching":
            raise GoalError(f"node {node_id} does not have a prepared agent dispatch")
        assignment = cast(AgentAssignment, node["assignment"])
        if assignment.get("dispatch_token") != dispatch_token:
            raise GoalError(f"dispatch token {dispatch_token!r} does not match prepared assignment")
        node["status"] = "pending"
        node["assignment"] = None
        self.record_event("abort_agent", node_id=node_id, details={"dispatch_token": dispatch_token})

    def prepare_external_wait(
        self,
        node_id: str,
        label: str,
        event_note: str,
        log_file: str,
        lock_file: str,
        startup_file: str,
    ) -> str:
        if self.state["status"] != "open":
            raise GoalError(f"cannot prepare a wait while goal is {self.state['status']}")
        require_string(self.state.get("thread"), "goal session")
        node = self.get_node(node_id)
        if node["kind"] != "external":
            raise GoalError(f"node {node_id} is {node['kind']}, not external")
        if node["status"] != "running":
            raise GoalError(f"node {node_id} is {node['status']}, not running")
        if node["wait"] is not None:
            raise GoalError(f"node {node_id} already has a prepared wait")
        watch_id = uuid.uuid4().hex
        node["wait"] = {
            "label": label,
            "event_note": event_note,
            "client": self.state["client"],
            "thread": cast(str, self.state["thread"]),
            "log_file": str(storage.absolute_path(log_file)),
            "lock_file": str(storage.absolute_path(lock_file)),
            "startup_file": str(storage.absolute_path(startup_file)),
            "since": utc_now(),
            "watch_id": watch_id,
            "phase": "prepared",
        }
        self.record_event("prepare_wait", node_id=node_id, details={"watch_id": watch_id})
        return watch_id

    def activate_external_wait(self, node_id: str, watch_id: str) -> None:
        if self.state["status"] != "open":
            raise GoalError(f"cannot activate a wait while goal is {self.state['status']}")
        node = self.get_node(node_id)
        wait = node.get("wait")
        if node["status"] != "running" or not isinstance(wait, dict):
            raise GoalError(f"node {node_id} does not have a prepared wait")
        if wait.get("phase") != "prepared":
            raise GoalError(f"node {node_id} wait is already active")
        if wait.get("watch_id") != watch_id:
            raise GoalError(f"watch id {watch_id!r} does not match the prepared wait")
        try:
            receipt = json.loads(Path(wait["startup_file"]).read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError) as exc:
            raise GoalError("watcher startup receipt is not available") from exc
        activation_deadline = startup_receipt_deadline(receipt, cast(WaitMetadata, wait), node_id, watch_id)
        if time.time() > activation_deadline:
            raise GoalError("watcher startup receipt has expired")
        if not lock_is_held(Path(wait["lock_file"])):
            raise GoalError("watcher no longer holds its lock")
        wait["phase"] = "active"
        node["status"] = "waiting"
        self.record_event("activate_wait", node_id=node_id, details={"watch_id": watch_id})

    def abort_external_wait(self, node_id: str, watch_id: str) -> None:
        if self.state["status"] not in {"open", "paused"}:
            raise GoalError(f"cannot abort a wait while goal is {self.state['status']}")
        node = self.get_node(node_id)
        wait = node.get("wait")
        recoverable = node["kind"] == "external" and node["status"] in {"running", "waiting"} and isinstance(wait, dict)
        if not recoverable:
            raise GoalError(f"node {node_id} does not have a prepared or active wait")
        if wait.get("watch_id") != watch_id:
            raise GoalError(f"watch id {watch_id!r} does not match current wait")
        node["status"] = "running"
        node["wait"] = None
        self.record_event("abort_wait", node_id=node_id, details={"watch_id": watch_id})

    def wake_node(
        self,
        node_id: str,
        event_id: str,
        event: str,
        external_status: str | None,
    ) -> tuple[str, bool]:
        node = self.get_node(node_id)
        last_event = node.get("last_event")
        if isinstance(last_event, dict) and last_event.get("event_id") == event_id:
            if last_event.get("event") != event or last_event.get("status") != external_status:
                raise GoalError(f"event id {event_id!r} was already used differently")
            return str(node["status"]), True

        if node["kind"] != "external":
            raise GoalError(f"node {node_id} is {node['kind']}, not external")
        if node["status"] != "waiting":
            raise GoalError(f"node {node_id} is {node['status']}, not waiting")
        wait = cast(WaitMetadata, node["wait"])
        if event_id != wait["watch_id"]:
            raise GoalError(f"event id {event_id!r} does not match active watch {wait['watch_id']!r}")
        node["last_event"] = {
            "event_id": event_id,
            "event": event,
            "status": external_status,
            "at": utc_now(),
        }
        node["status"] = "running"
        node["wait"] = None
        self.record_event(
            "wake_node",
            node_id=node_id,
            details={"event": event, "event_id": event_id, "status": external_status},
        )
        return str(node["status"]), False

    def complete_node(self, node_id: str, summary: str, artifacts: list[str]) -> None:
        node = self.get_node(node_id)
        if node["status"] != "running":
            raise GoalError(f"node {node_id} is {node['status']}, not running")
        artifacts = list(dict.fromkeys(artifacts))
        missing = self._missing_artifacts(node, artifacts)
        if missing:
            raise GoalError(f"node {node_id} is missing expected artifacts: {missing}")
        node["status"] = "completed"
        node["result"] = summary
        node["artifacts"] = artifacts
        node["completed_at"] = utc_now()
        self.state["verification"] = None
        self.record_event("complete_node", node_id=node_id, details={"artifacts": artifacts})

    def fail_node(self, node_id: str, summary: str) -> None:
        node = self.get_node(node_id)
        if node["status"] in {"completed", "failed", "cancelled"}:
            raise GoalError(f"node {node_id} cannot fail from {node['status']}")
        if node["status"] == "dispatching":
            raise GoalError(f"abort agent dispatch {node_id} before marking it failed")
        node["status"] = "failed"
        node["result"] = summary
        node["failed_at"] = utc_now()
        node["wait"] = None
        self.state["verification"] = None
        self.record_event("fail_node", node_id=node_id)

    def retry_node(self, node_id: str) -> None:
        if self.state["status"] != "open":
            raise GoalError(f"cannot retry a node while goal is {self.state['status']}")
        node = self.get_node(node_id)
        if node["status"] != "failed":
            raise GoalError(f"node {node_id} is {node['status']}, not failed")
        attempt: NodeAttempt = {
            "outcome": "failed",
            "result": cast(str, node["result"]),
            "failed_at": node["failed_at"],
        }
        if "started_at" in node:
            attempt["started_at"] = node["started_at"]
        assignment = node.get("assignment")
        if assignment is not None:
            attempt["assignment"] = cast(AgentAssignment, dict(assignment))
        last_event = node.get("last_event")
        if last_event is not None:
            attempt["last_event"] = cast(WatchEvent, dict(last_event))
        node["attempts"].append(attempt)
        node["status"] = "pending"
        node["result"] = None
        node["wait"] = None
        node["last_event"] = None
        node["assignment"] = None
        node.pop("started_at", None)
        node.pop("failed_at", None)
        self.state["verification"] = None
        self.record_event("retry_node", node_id=node_id)

    def verify(self, summary: str, checks: list[str]) -> None:
        if self.state["status"] != "open":
            raise GoalError(f"cannot verify a goal while it is {self.state['status']}")
        nodes = self.nodes
        if not nodes:
            raise GoalError("cannot verify a goal with no nodes")
        incomplete = [node_id for node_id, node in nodes.items() if node["status"] != "completed"]
        if incomplete:
            raise GoalError(f"cannot verify; incomplete nodes: {incomplete}")
        self.state["verification"] = {
            "summary": summary,
            "checks": list(dict.fromkeys(checks)),
            "verified_at": utc_now(),
        }
        self.record_event("verify_goal", details={"checks": checks})

    def pause(self) -> None:
        if self.state["status"] != "open":
            raise GoalError(f"cannot pause a {self.state['status']} goal")
        self.state["status"] = "paused"
        self.record_event("pause_goal")

    def resume(self) -> None:
        if self.state["status"] != "paused":
            raise GoalError(f"goal is {self.state['status']}, not paused")
        self.state["status"] = "open"
        self.record_event("resume_goal")

    def cancel(self) -> None:
        if self.state["status"] == "completed":
            raise GoalError("cannot cancel a completed goal")
        self.state["status"] = "cancelled"
        for node in self.nodes.values():
            if node["status"] not in {"completed", "failed"}:
                node["status"] = "cancelled"
                node["wait"] = None
        self.record_event("cancel_goal")

    def finish(self, summary: str) -> None:
        if self.state["status"] != "open":
            raise GoalError(f"cannot finish a goal while it is {self.state['status']}")
        if self.state.get("verification") is None:
            raise GoalError("cannot finish before objective verification")
        self.state["status"] = "completed"
        self.state["result"] = summary
        self.state["completed_at"] = utc_now()
        self.record_event("finish_goal")


# Persistence: load, lock, and atomically rewrite one durable goal file


class GoalStore:
    """Load and atomically update one durable goal file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(os.path.realpath(storage.absolute_path(path)))

    def load(self) -> GoalGraph:
        state = storage.load_state_json(self.path, GoalError)
        graph = GoalGraph(state)
        graph.validate()
        return graph

    def create(self, graph: GoalGraph) -> None:
        with self._locked():
            if self.path.exists():
                raise GoalError(f"state file already exists: {self.path}")
            graph.validate()
            self.write(graph.state)

    def write(self, state: GoalState) -> None:
        storage.atomic_write_json(self.path, state)

    @contextmanager
    def edit(self, source: str = "agent") -> Generator[GoalGraph, None, None]:
        with self._locked():
            graph = self.load()
            original_state = copy.deepcopy(graph.state)
            yield graph  # noqa: RUF075 - failed edits must not be committed
            if graph.state != original_state:
                for event in graph.events[len(original_state["events"]) :]:
                    event["source"] = source
                graph.validate()
                graph.state["updated_at"] = utc_now()
                self.write(graph.state)

    @contextmanager
    def _locked(self) -> Generator[None, None, None]:
        with storage.file_lock(self.path):
            yield


if __name__ == "__main__":
    from .goal_cli import main

    raise SystemExit(main())
