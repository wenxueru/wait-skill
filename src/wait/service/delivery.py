"""Deliver saved wake events to their owning sessions."""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from weakref import WeakValueDictionary

from .. import runtime
from ..clients import codex
from . import process

DELIVERED_NOTIFICATIONS = frozenset({"started", "queued", "completed", "native_pending"})


@dataclass(eq=False)
class _Wake:
    args: argparse.Namespace
    result: dict[str, object]
    cancel: asyncio.Event
    persist: Callable[[], None]
    done: asyncio.Event = field(default_factory=asyncio.Event)
    error: Exception | None = None

    @property
    def delay(self) -> float:
        return float(self.result.get("next_notification_at", 0)) - time.time()

    def current(self) -> bool:
        return not self.cancel.is_set() and runtime.watch_is_current(self.args)

    def save(self) -> None:
        try:
            self.persist()
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
            # Let the owning watcher handle its own storage failure.
            self.error = exc
            self.done.set()

    def count_attempt(self) -> None:
        attempts = int(self.result.get("notification_attempts", 0))
        if self.result.get("notification") == "failed_retrying":
            # Older persisted rejections used the total attempt count.
            self.result.setdefault("notification_failures", attempts)
        self.result.pop("next_notification_at", None)
        self.result.update(notification="attempting", notification_attempts=attempts + 1)

    def record(self, status: str, receipt: dict[str, object]) -> None:
        self.result.update(receipt)
        if status == "failed":
            self.result["notification_failures"] = int(self.result.get("notification_failures", 0)) + 1
        max_failures, _ = runtime.notification_limits(self.args)
        retry = status in {"busy", "notification_unavailable"} or (
            status == "failed" and int(self.result["notification_failures"]) < max_failures
        )
        if retry:
            attempts = int(self.result["notification_attempts"])
            delay = min(self.args.notification_retry_interval * 2 ** min(attempts - 1, 10), 300.0)
            self.result.update(notification=f"{status}_retrying", next_notification_at=time.time() + delay)
        else:
            self.result["notification"] = "failed" if status == "launch_failed" else status
            self.done.set()
        self.save()

    async def wait_for_retry(self) -> None:
        # A newer wake can carry a busy/offline event before its own retry timer fires.
        async with asyncio.TaskGroup() as tasks:
            cancelled = tasks.create_task(self.cancel.wait())
            delivered = tasks.create_task(self.done.wait())
            _, pending = await asyncio.wait([cancelled, delivered], timeout=self.delay, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()


class _Session:
    def __init__(self) -> None:
        self.sending: asyncio.Event | None = None
        self.pending: list[_Wake] = []

    def companions(self, first: _Wake, timeout: float) -> list[_Wake]:
        return [
            item
            for item in self.pending
            if item is not first
            and not item.done.is_set()
            and not item.cancel.is_set()
            and item.args.remote == first.args.remote
            and item.args.token_env == first.args.token_env
            and runtime.notification_limits(item.args)[1] == timeout
        ]

    async def send(self, first: _Wake, timeout: float, watch_ids: Collection[str]) -> None:
        args = first.args
        batch: list[_Wake] = []

        async def prepare(server: codex.AppServer, thread: dict) -> str | None:
            limit = await server.batch_limit(thread) if self.companions(first, timeout) else 1
            # Fill spare slots with busy/offline retries only after the session is idle.
            ready, later = [first], []
            for item in self.companions(first, timeout):
                if item.delay <= 0:
                    ready.append(item)
                elif item.result.get("notification") in {"busy_retrying", "notification_unavailable_retrying"}:
                    later.append(item)
            for item in ready + later:
                if len(batch) == limit:
                    break
                if item.current():
                    item.count_attempt()
                    item.save()
                    if not item.done.is_set():
                        batch.append(item)
            return runtime.resume_message([item.args for item in batch], watch_ids) if batch else None

        status = "unconfirmed"
        receipt = {}
        try:
            code, stdout, stderr = await codex.notify(args.remote, args.thread, prepare, timeout, args.token_env)
            if code == runtime.EXIT_ACTIVATION_CANCELLED:
                return
            receipt.update(notification_exit_code=code, notification_stdout=stdout, notification_stderr=stderr)
            status = {
                0: "started",
                runtime.EXIT_NOTIFY_BUSY: "busy",
                runtime.EXIT_NOTIFY_FAILED: "notification_unavailable",
                runtime.EXIT_NOTIFY_REJECTED: "failed",
            }.get(code, "unconfirmed")
            if status == "started":
                receipt["delivered_at"] = time.time()
            if not batch:
                # No turn was sent. Persist each retry before touching the next watch.
                for item in [first, *self.companions(first, timeout)]:
                    if item.delay <= 0 and item.current():
                        item.count_attempt()
                        item.record(status, receipt)
        finally:
            for item in batch:
                item.record(status, receipt)


class WakeDelivery:
    """Serialize Codex sends per session, keeping each event's receipt and retry policy."""

    def __init__(self, watch_ids: Collection[str] = ()) -> None:
        self.watch_ids = watch_ids
        self._sessions = WeakValueDictionary[str, _Session]()

    async def deliver(
        self,
        args: argparse.Namespace,
        result: dict[str, object],
        cwd: str,
        cancel_event: asyncio.Event,
        persist: Callable[[], None],
    ) -> int | None:
        notification = result.get("notification")
        if notification in DELIVERED_NOTIFICATIONS:
            return None
        if notification == "attempting":
            # A restarted waiter may have sent turn/start before losing the receipt.
            result["notification"] = "unconfirmed"
            persist()
            return runtime.EXIT_NOTIFY_FAILED
        if notification in {"unconfirmed", "failed"}:
            return runtime.EXIT_NOTIFY_FAILED
        if notification == "cancelled":
            return runtime.EXIT_ACTIVATION_CANCELLED
        if args.client == "claude":
            result.update(notification="native_pending", notification_attempts=0, available_at=time.time())
            persist()
            return None

        session = self._sessions.setdefault(args.thread, _Session()) if args.client == "codex" else _Session()
        item = _Wake(args, result, cancel_event, persist)
        session.pending.append(item)
        try:
            if args.client == "codex":
                # Include other results already runnable in this event-loop turn.
                await asyncio.sleep(0)
            while not item.done.is_set():
                if item.delay > 0:
                    await item.wait_for_retry()
                while session.sending and not item.done.is_set():
                    await session.sending.wait()
                if item.done.is_set():
                    break
                if not item.current():
                    result.update(notification="cancelled")
                    result.pop("next_notification_at", None)
                    return runtime.EXIT_ACTIVATION_CANCELLED
                if item.delay > 0:
                    continue
                _, timeout = runtime.notification_limits(args)
                if args.client == "codex":
                    session.sending = asyncio.Event()
                    try:
                        await session.send(item, timeout, self.watch_ids)
                    finally:
                        session.sending.set()
                        session.sending = None
                else:
                    await self._run_client(item, cwd, timeout)
        finally:
            session.pending.remove(item)
        if item.error:
            raise item.error
        return None if result.get("notification") in DELIVERED_NOTIFICATIONS else runtime.EXIT_NOTIFY_FAILED

    async def _run_client(self, item: _Wake, cwd: str, timeout: float) -> None:
        args = item.args
        command = runtime.notification_command(
            args.client, args.thread, runtime.resume_message([args], self.watch_ids), args.resume_args
        )
        item.count_attempt()
        item.persist()
        outcome = await process.run_program(command, timeout, cwd)
        receipt = {
            "notification_exit_code": outcome["exit_code"],
            "notification_stdout": outcome["stdout"],
            "notification_stderr": outcome["stderr"] or outcome.get("error", ""),
        }
        if outcome.get("output_truncated"):
            receipt["notification_output_truncated"] = True
        if outcome["event"] == "start_failed":
            status = "launch_failed"
        elif outcome["event"] == "timeout":
            status = "unconfirmed"
        elif outcome["exit_code"] == 0:
            status = "completed"
            receipt["delivered_at"] = time.time()
        else:
            status = "failed"
        item.record(status, receipt)
