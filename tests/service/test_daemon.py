from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from wait import storage
from wait.clients import codex
from wait.service import daemon as waitd
from wait.service import process


class WaitDaemonTest(unittest.IsolatedAsyncioTestCase):
    async def test_goal_program_activation_and_wake(self) -> None:
        state = self.root / "goal.json"

        async def goal(operation: str, *arguments: str) -> dict:
            response = await self.daemon.dispatch({
                "operation": "goal",
                "cwd": str(self.root),
                "argv": [operation, "--state", str(state), *arguments],
            })
            self.assertEqual(response["code"], 0, response)
            return response["output"]

        await goal("init", "--objective", "Verify deployment", "--client", "claude", "--session", "native-test")
        await goal("add", "--id", "deploy", "--title", "Deploy", "--kind", "external")
        await goal("start", "--id", "deploy")
        log, lock, startup = (self.root / name for name in ("watch.json", "watch.lock", "started.json"))
        prepared = await goal(
            "wait",
            "--id",
            "deploy",
            "--label",
            "deployment",
            "--event-note",
            "Recheck deployment and continue",
            "--log-file",
            str(log),
            "--lock-file",
            str(lock),
            "--startup-file",
            str(startup),
        )
        watch_id = prepared["watch_id"]
        submitted = self.daemon.submit(
            [
                "--label",
                "deployment",
                "--event-note",
                "Recheck deployment and continue",
                "--client",
                "claude",
                "--session",
                "native-test",
                "--event-id",
                watch_id,
                "--goal-state",
                str(state),
                "--goal-node",
                "deploy",
                "--log-file",
                str(log),
                "--lock-file",
                str(lock),
                "--startup-file",
                str(startup),
                "--activation-interval",
                ".01",
                "--notification-timeout",
                "5",
                "--",
                sys.executable,
                "-c",
                "print('Deployment failed'); raise SystemExit(2)",
            ],
            str(self.root),
        )
        task = self.daemon.tasks[submitted["watch_id"]]
        deadline = time.monotonic() + 2
        while not startup.exists():
            self.assertLess(time.monotonic(), deadline)
            await asyncio.sleep(0.01)
        self.assertFalse(log.exists())  # Program has not started before activation.
        await goal("activate-wait", "--id", "deploy", "--watch-id", watch_id)
        response = await asyncio.wait_for(self.daemon.follow(watch_id), 2)
        self.assertEqual(response["result"]["event"], "exited")
        self.assertEqual(response["result"]["exit_code"], 2)
        self.assertEqual(
            response["resume_message"],
            f"$wait goal resume {watch_id[:8]} — deployment",
        )
        self.assertEqual(json.loads(state.read_text())["nodes"]["deploy"]["status"], "waiting")
        with lock.open("a") as handle, self.assertRaises(BlockingIOError):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        await goal("wake", "--id", "deploy", "--event-id", watch_id, "--event", "exited")
        await asyncio.wait_for(task, 2)
        self.assertEqual(json.loads(state.read_text())["nodes"]["deploy"]["status"], "running")

    async def test_program_result_is_not_a_business_status(self) -> None:
        argv = [
            "--label",
            "raw",
            "--",
            sys.executable,
            "-c",
            "import sys; print('{\"status\":\"NotReady\"}'); print('details', file=sys.stderr); sys.exit(42)",
        ]
        submitted = self.daemon.submit(argv, str(self.root))
        await self.daemon.tasks[submitted["watch_id"]]
        record = self.daemon.watchers[submitted["watch_id"]]
        self.assertEqual(record["state"], "completed")  # Program ended; not business success.
        self.assertEqual(record["result"]["event"], "exited")
        self.assertEqual(record["result"]["exit_code"], 42)
        self.assertEqual(record["result"]["stdout"], '{"status":"NotReady"}\n')
        self.assertEqual(record["result"]["stderr"], "details\n")

    async def test_start_failure_is_available_to_native_callback(self) -> None:
        submitted = self.daemon.submit(
            [
                "--label",
                "missing",
                "--client",
                "claude",
                "--session",
                "test",
                "--",
                str(self.root / "missing-program"),
            ],
            str(self.root),
        )
        task = self.daemon.tasks[submitted["watch_id"]]
        response = await self.daemon.follow(submitted["watch_id"])
        await task
        self.assertEqual(response["result"]["event"], "start_failed")
        self.assertIn(submitted["watch_id"][:8], response["resume_message"])

    async def test_restart_does_not_repeat_an_unconfirmed_program(self) -> None:
        argv = self.watcher_argv("Ready")
        with patch.object(self.daemon, "_schedule"):
            submitted = self.daemon.submit(argv, str(self.root))
        record = self.daemon.watchers[submitted["watch_id"]]
        record["phase"] = "running"
        self.daemon.save()
        restored = waitd.WaitDaemon(self.root / "registry.json")
        with patch.object(process, "run_program", side_effect=AssertionError("must not replay")):
            await restored.restore()
            await restored.tasks[submitted["watch_id"]]
        recovered = restored.watchers[submitted["watch_id"]]
        self.assertEqual(recovered["recovery_action"], "reconcile_result")
        self.assertIn("recovered_at", recovered)
        self.assertEqual(recovered["result"]["event"], "interrupted")

    async def test_restart_recovers_a_durable_result_from_querying_phase(self) -> None:
        with patch.object(self.daemon, "_schedule"):
            submitted = self.daemon.submit(self.watcher_argv("Ready"), str(self.root))
        record = self.daemon.watchers[submitted["watch_id"]]
        args, _ = waitd.runtime.parse_job_args(record["argv"])
        durable = {
            "event": "exited",
            "event_id": submitted["watch_id"],
            "exit_code": 0,
            "stdout": "Ready\n",
            "stderr": "",
        }
        storage.persist_result(args.log_file, durable)
        record["phase"] = "querying"
        self.daemon.save()

        restored = waitd.WaitDaemon(self.root / "registry.json")
        await restored.restore()
        await restored.tasks[submitted["watch_id"]]
        result = restored.watchers[submitted["watch_id"]]["result"]
        self.assertEqual(result["event"], "exited")
        self.assertEqual(result["stdout"], "Ready\n")

    async def test_watcher_failure_records_exception_details(self) -> None:
        with patch.object(self.daemon, "_watch", new=AsyncMock(side_effect=KeyError(2))):
            submitted = self.daemon.submit(self.watcher_argv("Ready"), str(self.root))
            await self.daemon.tasks[submitted["watch_id"]]
        result = self.daemon.watchers[submitted["watch_id"]]["result"]
        self.assertEqual(self.daemon.watchers[submitted["watch_id"]]["state"], "failed")
        self.assertEqual(result["event"], "watcher_failed")
        self.assertEqual(result["exception_type"], "KeyError")
        self.assertEqual(result["exception_repr"], "KeyError(2)")
        self.assertIn("KeyError: 2", result["traceback"])

    async def test_watcher_failure_starts_a_codex_wake(self) -> None:
        with patch.object(self.daemon, "_execute_program", side_effect=KeyError(2)):
            submitted = self.daemon.submit(
                ["--client", "codex", "--session", "thread-1", *self.watcher_argv("Ready")],
                str(self.root),
            )
            await self.daemon.tasks[submitted["watch_id"]]
        record = self.daemon.watchers[submitted["watch_id"]]
        self.assertEqual(record["state"], "failed")
        self.assertEqual(record["result"]["event"], "watcher_failed")
        self.assertEqual(record["result"]["notification"], "started")
        self.assertEqual(json.loads(await asyncio.to_thread(Path(submitted["log_file"]).read_text))["notification"], "started")
        args, _ = waitd.runtime.parse_job_args(record["argv"])
        self.assertEqual(self.server.start_turn.await_args.args[1], waitd.runtime.resume_message([args]))

    async def test_watcher_failure_preserves_program_log_and_notifies(self) -> None:
        async def fail_after_result(*_args: object) -> None:
            storage.persist_result(
                self.root / "watch.json",
                {"event": "exited", "event_id": submitted["watch_id"], "stdout": "Ready\n"},
            )
            raise OSError(2, "registry unavailable")

        with patch.object(self.daemon, "_watch", side_effect=fail_after_result):
            submitted = self.daemon.submit(
                ["--client", "codex", "--session", "thread-1", *self.watcher_argv("Ready")],
                str(self.root),
            )
            await self.daemon.tasks[submitted["watch_id"]]
        result = self.daemon.watchers[submitted["watch_id"]]["result"]
        self.assertEqual(result["event"], "watcher_failed")
        self.assertEqual(result["notification"], "started")
        self.assertEqual(result["durable_result"]["stdout"], "Ready\n")
        self.assertEqual(json.loads((self.root / "watch.json").read_text())["event"], "exited")
        self.server.start_turn.assert_awaited_once()

    async def test_watcher_failure_reaches_claude_follow(self) -> None:
        with patch.object(self.daemon, "_watch", new=AsyncMock(side_effect=KeyError(2))):
            submitted = self.daemon.submit(
                ["--client", "claude", "--session", "session-1", *self.watcher_argv("Ready")],
                str(self.root),
            )
            task = self.daemon.tasks[submitted["watch_id"]]
            response = await asyncio.wait_for(self.daemon.follow(submitted["watch_id"]), 2)
            await task
        self.assertEqual(response["result"]["event"], "watcher_failed")
        self.assertEqual(response["result"]["notification"], "native_pending")

    async def test_storage_failure_reaches_follower_without_sending_an_unrecorded_wake(self) -> None:
        submitted = self.daemon.submit(["--session", "thread-1", *self.watcher_argv("Ready")], str(self.root))
        task = self.daemon.tasks[submitted["watch_id"]]
        follower = asyncio.create_task(self.daemon.follow(submitted["watch_id"]))
        original_save = self.daemon.save

        def save_pending_only():
            record = self.daemon.watchers[submitted["watch_id"]]
            if record["result"]["notification"] != "pending":
                raise OSError("registry unavailable")
            original_save()

        with (
            patch.object(self.daemon, "_watch", side_effect=KeyError(2)),
            patch.object(self.daemon, "save", side_effect=save_pending_only),
        ):
            response = await asyncio.wait_for(follower, 2)
            await task
        self.server.start_turn.assert_not_awaited()
        self.assertEqual(self.daemon.watchers[submitted["watch_id"]]["state"], "failed")
        self.assertEqual(response["result"]["event"], "watcher_failed")
        self.assertIn("registry unavailable", response["result"]["persistence_error"])

    async def test_multiple_querying_watches_recover_as_interrupted(self) -> None:
        with patch.object(self.daemon, "_schedule"):
            submitted = []
            for index in range(7):
                argv = self.watcher_argv("Waiting")
                argv[argv.index("--label") + 1] = f"watch-{index}"
                argv[argv.index("--lock-file") + 1] = str(self.root / f"watch-{index}.lock")
                argv[argv.index("--log-file") + 1] = str(self.root / f"watch-{index}.json")
                item = self.daemon.submit(["--client", "codex", "--session", f"thread-{index}", *argv], str(self.root))
                self.daemon.watchers[item["watch_id"]]["phase"] = "querying"
                submitted.append(item)
        self.daemon.save()
        restored = waitd.WaitDaemon(self.root / "registry.json")
        await restored.restore()
        await asyncio.gather(*(restored.tasks[item["watch_id"]] for item in submitted))
        self.assertEqual(self.server.start_turn.await_count, 7)
        for item in submitted:
            record = restored.watchers[item["watch_id"]]
            self.assertEqual(record["result"]["event"], "interrupted")
            self.assertEqual(record["result"]["notification"], "started")
            self.assertEqual(json.loads(await asyncio.to_thread(Path(item["log_file"]).read_text))["event"], "interrupted")

    async def test_watcher_failure_does_not_repeat_an_accepted_wake(self) -> None:
        async def fail_after_delivery(*_args: object) -> None:
            storage.persist_result(
                self.root / "watch.json",
                {
                    "event": "exited",
                    "event_id": submitted["watch_id"],
                    "notification": "queued",
                    "notification_attempts": 1,
                },
            )
            raise OSError(2, "registry unavailable")

        with patch.object(self.daemon, "_watch", side_effect=fail_after_delivery):
            submitted = self.daemon.submit(
                ["--client", "codex", "--session", "thread-1", *self.watcher_argv("Ready")],
                str(self.root),
            )
            await self.daemon.tasks[submitted["watch_id"]]
        self.server.start_turn.assert_not_awaited()
        record = self.daemon.watchers[submitted["watch_id"]]
        self.assertEqual(record["phase"], "finalizing")
        self.assertEqual(record["result"]["event"], "watcher_failed")
        self.assertEqual(record["result"]["notification"], "queued")

    async def test_many_watchers_finish_with_a_valid_registry(self) -> None:
        submitted = []
        for index in range(20):
            submitted.append(
                self.daemon.submit(
                    [
                        "--label",
                        f"stress-{index}",
                        "--lock-file",
                        str(self.root / f"stress-{index}.lock"),
                        "--log-file",
                        str(self.root / f"stress-{index}.json"),
                        "--",
                        sys.executable,
                        "-c",
                        f"print({index})",
                    ],
                    str(self.root),
                )
            )
        await asyncio.gather(*(self.daemon.tasks[item["watch_id"]] for item in submitted))
        registry = json.loads((self.root / "registry.json").read_text())
        for item in submitted:
            record = registry["watchers"][item["watch_id"]]
            self.assertEqual(record["state"], "completed")
            self.assertEqual(record["result"]["event"], "exited")

    def test_service_rejects_query_flags(self) -> None:
        with self.assertRaisesRegex(ValueError, "legacy status-matching CLI was removed"):
            self.daemon.submit(["--label", "x", "--ready", "Ready", "--", "true"], str(self.root))

    async def test_minimal_wait_generates_paths_and_resume_message(self) -> None:
        argv = [
            "--label",
            "minimal",
            "--client",
            "claude",
            "--session",
            "native-test",
            "--",
            sys.executable,
            "-c",
            "print('Ready')",
        ]
        submitted = self.daemon.submit(argv, str(self.root))
        task = self.daemon.tasks[submitted["watch_id"]]
        response = await asyncio.wait_for(self.daemon.follow(submitted["watch_id"]), 2)
        await task
        self.assertEqual(response["result"]["event"], "exited")
        self.assertIn(f"$wait resume {submitted['watch_id'][:8]} —", response["resume_message"])
        self.assertTrue(await asyncio.to_thread(Path(submitted["log_file"]).is_file))
        self.assertTrue(await asyncio.to_thread(Path(submitted["lock_file"]).is_file))
        record = self.daemon.watchers[submitted["watch_id"]]
        args, command = waitd.runtime.parse_job_args(record["argv"])
        self.assertEqual(command, argv[argv.index("--") + 1 :])
        self.assertEqual(args.event_id, submitted["watch_id"])

    async def test_automatic_lock_rejects_duplicate_without_overwriting_log(self) -> None:
        argv = ["--label", "minimal", "--timeout", "10", "--", sys.executable, "-c", "import time; time.sleep(30)"]
        first = self.daemon.submit(argv, str(self.root))
        second = self.daemon.submit(argv, str(self.root))
        self.assertEqual(first["lock_file"], second["lock_file"])
        self.assertNotEqual(first["log_file"], second["log_file"])
        await asyncio.wait_for(self.daemon.tasks[second["watch_id"]], 2)
        self.assertEqual(self.daemon.watchers[second["watch_id"]]["code"], 75)
        self.daemon.cancel(first["watch_id"])
        await self.daemon.tasks[first["watch_id"]]

    async def test_automatic_defaults_preserve_explicit_paths(self) -> None:
        argv = self.watcher_argv("Ready")
        submitted = self.daemon.submit(argv, str(self.root))
        self.assertEqual(submitted["log_file"], str(self.root / "watch.json"))
        args, _ = waitd.runtime.parse_job_args(self.daemon.watchers[submitted["watch_id"]]["argv"])
        self.assertEqual(str(args.lock_file), submitted["lock_file"])
        await self.daemon.tasks[submitted["watch_id"]]

    async def test_native_goal_wait_retains_lock_until_ack_or_delivery_deadline(self) -> None:
        for acknowledge in (False, True):
            with self.subTest(acknowledge=acknowledge):
                argv = self.watcher_argv("Ready")
                argv[:0] = ["--client", "claude", "--session", "native-test", "--event-id", "native"]
                args, command = waitd.runtime.parse_job_args(argv)
                args.goal_state = self.root / "goal.json"
                args.wake_ack_timeout = 0.001
                args.notification_timeout = 0.15
                args.activation_interval = 0.005
                available_at = time.time()
                result = {"event": "exited", "notification": "native_pending", "available_at": available_at}
                record = {
                    "watch_id": "native",
                    "argv": argv,
                    "cwd": str(self.root),
                    "state": "active",
                    "phase": "notifying",
                    "code": 0,
                    "result": result,
                }
                self.daemon.watchers["native"] = record
                with patch.object(waitd.runtime, "goal_wait_is_current", return_value=True) as current:
                    task = asyncio.create_task(self.daemon._watch(args, command, record, asyncio.Event()))
                    await asyncio.sleep(0.03)
                    self.assertFalse(task.done())
                    with args.lock_file.open("a") as lock, self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertEqual(record["wake_ack_deadline_at"], available_at + 0.15)
                    if acknowledge:
                        response = await self.daemon.follow("native")
                        self.assertEqual(response["result"]["event"], "exited")
                        current.return_value = False
                    _, code = await asyncio.wait_for(task, 1)
                self.assertEqual(code, 0 if acknowledge else waitd.runtime.EXIT_NOTIFY_FAILED)
                self.assertEqual(result["notification"], "native_pending" if acknowledge else "unconfirmed")
                self.assertEqual(json.loads(args.log_file.read_text())["event"], "exited")

    async def test_follow_disconnect_cancels_pending_request(self) -> None:
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def pending_request(request: object) -> dict[str, object]:
            started.set()
            try:
                return await asyncio.Future()
            finally:
                cancelled.set()

        reader = asyncio.StreamReader()
        reader.feed_data(b'{"operation":"follow","watch_id":"test","timeout":60}\n')
        writer = Mock(wait_closed=AsyncMock())
        with patch.object(self.daemon, "dispatch", side_effect=pending_request):
            client = asyncio.create_task(waitd.handle_client(self.daemon, reader, writer))
            await asyncio.wait_for(started.wait(), 1)
            reader.feed_eof()
            await asyncio.wait_for(client, 1)
        self.assertTrue(cancelled.is_set())
        writer.write.assert_not_called()
        writer.close.assert_called_once()

    async def test_native_follow_receives_event_without_spawning_resume(self) -> None:
        argv = self.watcher_argv("Ready")
        argv[0:0] = ["--client", "claude", "--session", "native-test"]
        with patch.object(waitd.runtime, "notification_command", side_effect=AssertionError("must not resume")):
            submitted = self.daemon.submit(argv, str(self.root))
            task = self.daemon.tasks[submitted["watch_id"]]
            response = await self.daemon.dispatch({"operation": "follow", "watch_id": submitted["watch_id"], "timeout": 2})
            await task
        self.assertEqual(response["result"]["event"], "exited")
        self.assertEqual(response["result"]["notification"], "native_pending")
        self.assertIn(submitted["watch_id"][:8], response["resume_message"])
        self.assertEqual(json.loads((self.root / "watch.json").read_text())["notification"], "native_pending")
        repeated = await self.daemon.follow(submitted["watch_id"])
        self.assertEqual(repeated["result"], response["result"])

    async def test_follow_timeout_does_not_cancel_watcher(self) -> None:
        submitted = self.daemon.submit(self.watcher_argv("Waiting"), str(self.root))
        try:
            with self.assertRaisesRegex(ValueError, "follow timed out"):
                await self.daemon.dispatch({"operation": "follow", "watch_id": submitted["watch_id"], "timeout": 0.02})
            self.assertEqual(self.daemon.watchers[submitted["watch_id"]]["state"], "active")
        finally:
            self.daemon.cancel(submitted["watch_id"])
            await self.daemon.tasks[submitted["watch_id"]]

    async def test_follow_reports_cancellation(self) -> None:
        submitted = self.daemon.submit(self.watcher_argv("Waiting"), str(self.root))
        follower = asyncio.create_task(self.daemon.follow(submitted["watch_id"]))
        await asyncio.sleep(0)
        self.daemon.cancel(submitted["watch_id"])
        self.assertEqual((await asyncio.wait_for(follower, 1))["state"], "cancelled")
        await self.daemon.tasks[submitted["watch_id"]]

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.daemon = waitd.WaitDaemon(self.root / "registry.json")
        preflight = patch.object(waitd.runtime, "preflight_codex_remote", return_value="unix:///test.sock")
        self.enterContext(preflight)
        connection = self.enterContext(patch.object(codex, "AppServer", autospec=True))
        self.server = connection.return_value.__aenter__.return_value
        self.server.ready_thread = AsyncMock(return_value={"status": {"type": "idle"}})
        self.server.start_turn = AsyncMock(return_value={"status": "started"})
        self.server.batch_limit = AsyncMock(return_value=2)

    def watcher_argv(self, status: str) -> list[str]:
        return [
            "--label",
            "demo",
            "--event-note",
            "Recheck demo state",
            "--timeout",
            "2",
            "--lock-file",
            str(self.root / "watch.lock"),
            "--log-file",
            str(self.root / "watch.json"),
            "--",
            sys.executable,
            "-c",
            f"import time; time.sleep({30 if status == 'Waiting' else 0}); print({status!r})",
        ]

    async def test_manual_wait_retains_session_without_notification(self) -> None:
        with patch.object(waitd.runtime, "preflight_codex_remote") as preflight:
            submitted = self.daemon.submit(
                [
                    "--client",
                    "codex",
                    "--session",
                    "manual-session",
                    "--no-notify",
                    *self.watcher_argv("Ready"),
                ],
                str(self.root),
            )
            await self.daemon.tasks[submitted["watch_id"]]
        preflight.assert_not_called()
        record = self.daemon.watchers[submitted["watch_id"]]
        self.assertEqual(record["session"], "manual-session")
        self.assertEqual(record["state"], "completed")
        self.assertEqual(record["result"]["stdout"].strip(), "Ready")
        self.assertEqual(record["notification_channel"]["status"], "disabled")

    async def test_cancelled_program_is_reaped_before_lock_release(self) -> None:
        pid_file = self.root / "program.pid"
        argv = self.watcher_argv("Waiting")
        argv[-1] = (
            f"import os,time; from pathlib import Path; Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(30)"
        )
        submitted = self.daemon.submit(argv, str(self.root))
        task = self.daemon.tasks[submitted["watch_id"]]
        for _ in range(100):
            if pid_file.exists():
                break
            await asyncio.sleep(0.01)
        self.assertTrue(pid_file.exists())
        pid = int(pid_file.read_text())
        task.cancel()
        await task
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        with (self.root / "watch.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    async def test_program_stops_if_startup_cannot_be_recorded(self) -> None:
        child = None

        def fail(pid):
            nonlocal child
            child = pid
            raise OSError("registry unavailable")

        with self.assertRaisesRegex(OSError, "registry unavailable"):
            await process.run_program([sys.executable, "-c", "import time; time.sleep(30)"], 2, str(self.root), fail)

        self.assertIsNotNone(child)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    async def test_activation_timeout_writes_log(self) -> None:
        args, command = waitd.runtime.parse_job_args(self.watcher_argv("Ready"))
        args.goal_state = self.root / "goal.json"
        args.goal_node = "deploy"
        args.startup_file = self.root / "started.json"
        args.event_id = "activation"
        record = {
            "watch_id": "activation",
            "phase": "activating",
            "state": "active",
            "deadline_at": time.time() + 1,
            "submitted_at": time.time(),
            "activation_deadline_at": time.time() - 1,
        }
        with patch.object(waitd.runtime, "goal_wait_phase", return_value="prepared"):
            result, code = await self.daemon._watch(args, command, record, asyncio.Event())
        self.assertEqual(code, 76)
        self.assertEqual(result["event"], "activation_timeout")
        self.assertEqual(json.loads(args.log_file.read_text()), result)

    async def test_codex_preflight_failure_does_not_start_query(self) -> None:
        log = self.root / "unavailable.json"
        with (
            patch.object(
                waitd.runtime,
                "preflight_codex_remote",
                side_effect=waitd.runtime.NotificationUnavailable("notification_unavailable: missing endpoint"),
            ),
            self.assertRaisesRegex(ValueError, "notification_unavailable"),
        ):
            self.daemon.submit(
                [
                    "--label",
                    "demo",
                    "--client",
                    "codex",
                    "--session",
                    "thread-1",
                    "--log-file",
                    str(log),
                    "--",
                    sys.executable,
                    "-c",
                    "raise SystemExit(99)",
                ],
                str(self.root),
            )
        result = json.loads(log.read_text())
        self.assertEqual(result["query_status"], "not_started")
        self.assertEqual(result["notification"], "notification_unavailable")
        self.assertFalse(self.daemon.tasks)

    async def test_codex_offline_delivery_survives_restart_without_rerunning_query(self) -> None:
        self.server.ready_thread.side_effect = [OSError(), OSError(), {"status": {"type": "idle"}}]
        with patch.object(process, "run_program", wraps=process.run_program) as execute:
            submitted = self.daemon.submit(
                [
                    "--session",
                    "session",
                    "--notification-retry-interval",
                    "0.05",
                    "--max-notification-attempts",
                    "1",
                    *self.watcher_argv("Ready"),
                ],
                str(self.root),
            )
            watch_id = submitted["watch_id"]
            task = self.daemon.tasks[watch_id]
            async with asyncio.timeout(2):
                while self.server.ready_thread.await_count < 2:
                    await self.daemon.changed.wait()
            self.assertFalse(task.done())
            task.cancel()
            await task

            restored = waitd.WaitDaemon(self.root / "registry.json")
            record = restored.watchers[watch_id]
            self.assertEqual(record["phase"], "notifying")
            self.assertEqual(record["result"]["notification"], "notification_unavailable_retrying")
            self.assertIn("next_notification_at", record["result"])
            self.assertEqual(record["result"]["stdout"], "Ready\n")

            await restored.restore()
            await asyncio.wait_for(restored.tasks[watch_id], 2)
        self.assertEqual(record["result"]["event_id"], watch_id)
        self.assertEqual(record["result"]["notification"], "started")
        execute.assert_awaited_once()
        self.assertIn(watch_id[:8], self.server.start_turn.await_args.args[1])

    async def test_codex_serializes_delivery_only_within_the_same_session(self) -> None:
        entered = {name: asyncio.Event() for name in ("first", "second", "other")}
        release = asyncio.Event()
        active = set()

        async def run(session, message):
            event_id = message.split()[2]
            self.assertNotIn(session, active)
            active.add(session)
            entered[event_id].set()
            if event_id == "first":
                await release.wait()
            active.remove(session)
            return {"event": "exited", "exit_code": 0, "stdout": "", "stderr": ""}

        async def deliver(event_id, session):
            args, _ = waitd.runtime.parse_job_args(self.watcher_argv("Ready"))
            args.event_id = event_id
            args.thread = session
            args.remote = "ws://localhost:7000" if event_id == "second" else "unix:///test.sock"
            args.log_file = self.root / f"{event_id}.json"
            record = {"watch_id": event_id, "cwd": str(self.root), "state": "active"}
            result = {"event": "exited", "event_id": event_id}
            return await self.daemon._deliver(args, result, record, asyncio.Event())

        with patch.object(self.server, "start_turn", side_effect=run):
            async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
                tasks.create_task(deliver("first", "shared"))
                await entered["first"].wait()
                tasks.create_task(deliver("second", "shared"))
                tasks.create_task(deliver("other", "independent"))
                await entered["other"].wait()
                self.assertFalse(entered["second"].is_set())
                release.set()
        self.assertTrue(entered["second"].is_set())

    async def test_busy_event_joins_new_wake_and_lost_receipt_is_not_replayed(self) -> None:
        records = {}

        async def deliver(name):
            args, _ = waitd.runtime.parse_job_args(self.watcher_argv("Ready"))
            args.thread = "session"
            args.event_id = name
            args.log_file = self.root / f"{name}.json"
            result = {"event_id": name, "event": "exited", "notification": "pending"}
            records[name] = result
            record = {"watch_id": name, "cwd": str(self.root), "state": "active"}
            return await self.daemon._deliver(args, result, record, asyncio.Event())

        def lose_ack(session, message):
            for name in ("first", "second"):
                self.assertIn(name, message)
                saved = json.loads((self.root / f"{name}.json").read_text())
                self.assertEqual(saved["notification"], "attempting")
            raise codex.Unconfirmed("lost reply")

        self.server.ready_thread.side_effect = [{"status": {"type": "active"}}, {"status": {"type": "idle"}}]
        self.server.start_turn.side_effect = lose_ack
        async with asyncio.timeout(2):
            first = asyncio.create_task(deliver("first"))
            while records.get("first", {}).get("notification") != "busy_retrying":
                await self.daemon.changed.wait()
            self.assertEqual(await asyncio.gather(first, deliver("second")), [70, 70])
        self.server.start_turn.assert_awaited_once()
        self.assertEqual([entry["notification_attempts"] for entry in records.values()], [2, 1])
        self.assertTrue(all(entry["notification"] == "unconfirmed" for entry in records.values()))

    async def test_batch_rechecks_ownership_and_retries_rejected_events_individually(self) -> None:
        cancelled = asyncio.Event()
        loop_state = self.root / "loop.json"
        loop_state.write_text(json.dumps({"session": "session", "status": "active", "phase": "waiting", "watch_id": "first"}))

        async def limit(*_):
            cancelled.set()
            return 3

        async def deliver(name, max_failures, cancel):
            args, _ = waitd.runtime.parse_job_args(self.watcher_argv("Ready"))
            args.thread = "session"
            args.event_id = name
            if name in {"first", "stale"}:
                args.loop_state = loop_state
            args.max_notification_attempts = max_failures
            args.notification_retry_interval = 0.001
            result = {"event_id": name, "event": "exited"}
            return await self.daemon.delivery.deliver(args, result, str(self.root), cancel, lambda: None)

        self.server.batch_limit.side_effect = limit
        self.server.start_turn.side_effect = [codex.RpcError("rejected"), {"status": "started"}]
        codes = await asyncio.gather(
            deliver("first", 1, asyncio.Event()),
            deliver("cancel", 1, cancelled),
            deliver("stale", 1, asyncio.Event()),
            deliver("second", 2, asyncio.Event()),
        )
        events = [call.args[1] for call in self.server.start_turn.await_args_list]
        self.assertEqual(codes, [70, 76, 76, None])
        self.assertEqual(
            events, ["$wait resume — 2 events\n- loop first — demo\n- wait second — demo", "$wait resume second — demo"]
        )

    async def test_codex_submit_reports_preflighted_channel(self) -> None:
        submitted = self.daemon.submit(
            ["--client", "codex", "--session", "session-1", *self.watcher_argv("Waiting")],
            str(self.root),
        )
        self.assertEqual(submitted["query_status"], "pending")
        self.assertEqual(
            submitted["notification_channel"],
            {"status": "ready", "remote": "unix:///test.sock"},
        )
        args, _ = waitd.runtime.parse_job_args(self.daemon.watchers[submitted["watch_id"]]["argv"])
        self.assertEqual(args.remote, "unix:///test.sock")  # Submission pins the endpoint.
        self.daemon.cancel(submitted["watch_id"])
        await self.daemon.tasks[submitted["watch_id"]]

    async def test_busy_backoff_is_shared_without_charging_early_retries(self) -> None:
        self.server.ready_thread.return_value = {"status": {"type": "active"}}
        records = []
        cancellations = []

        async def deliver(index):
            args, _ = waitd.runtime.parse_job_args(self.watcher_argv("Ready"))
            args.thread = "session"
            args.event_id = str(index)
            cancel = asyncio.Event()
            cancellations.append(cancel)
            result = {}
            records.append(result)
            await self.daemon.delivery.deliver(args, result, str(self.root), cancel, self.daemon.publish_change)

        async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
            for i in range(6):
                tasks.create_task(deliver(i))
            while len(records) < 6 or not all(r.get("notification") == "busy_retrying" for r in records):
                await self.daemon.changed.wait()
            deadlines = [r["next_notification_at"] for r in records]
            tasks.create_task(deliver(6))
            while len(records) < 7 or records[-1].get("notification") != "busy_retrying":
                await self.daemon.changed.wait()
            for cancel in cancellations:
                cancel.set()
            self.assertEqual(deadlines, [r["next_notification_at"] for r in records[:6]])
            self.assertEqual([r["notification_attempts"] for r in records], [1] * 7)
            self.assertEqual(self.server.ready_thread.await_count, 2)
            self.server.start_turn.assert_not_awaited()

    async def test_external_client_delivery_outcomes(self) -> None:
        for event, exit_code, status in (
            ("exited", 0, "completed"),
            ("exited", 1, "failed"),
            ("start_failed", None, "failed"),
            ("timeout", None, "unconfirmed"),
        ):
            with self.subTest(event=event, exit_code=exit_code):
                args, _ = waitd.runtime.parse_job_args([
                    "--client",
                    "cursor",
                    "--session",
                    "session",
                    *self.watcher_argv("Ready"),
                ])
                args.event_id = "delivery"
                result = {"event_id": "delivery", "event": "exited"}
                record = {"watch_id": "delivery", "cwd": str(self.root), "state": "active"}
                outcome = {"event": event, "exit_code": exit_code, "stdout": "", "stderr": ""}
                with patch.object(process, "run_program", return_value=outcome):
                    code = await self.daemon._deliver(args, result, record, asyncio.Event())
                self.assertEqual(code, None if status == "completed" else 70)
                self.assertEqual(json.loads(args.log_file.read_text())["notification"], status)

    async def test_short_wake_resolves_complete_recovery_record(self) -> None:
        argv = self.watcher_argv("Ready")
        note = "Full recovery instructions 保留完整说明 " * 5
        argv[argv.index("--event-note") + 1] = note
        argv[:0] = ["--event-id", "8934d9b399999999"]
        submitted = self.daemon.submit(argv, str(self.root))
        await self.daemon.tasks[submitted["watch_id"]]
        record = await self.daemon.dispatch({"operation": "show", "watch_id": "8934d9b3"})
        self.assertEqual(record["resume"]["event_id"], submitted["watch_id"])
        self.assertEqual(record["resume"]["log_file"], submitted["log_file"])
        self.assertEqual(record["resume"]["event_note"], note)
        restarted = waitd.WaitDaemon(self.daemon.registry_path)
        self.assertEqual(await restarted.dispatch({"operation": "show", "watch_id": "8934d9b3"}), record)
        self.daemon.watchers["8934d9b300000000"] = record
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            await self.daemon.dispatch({"operation": "show", "watch_id": "8934d9b3"})
        with self.assertRaisesRegex(ValueError, "unknown"):
            await self.daemon.dispatch({"operation": "show", "watch_id": "missing"})
        full = await self.daemon.dispatch({"operation": "show", "watch_id": submitted["watch_id"]})
        self.assertEqual(full, record)

    async def test_loop_restart_repairs_missing_timer_registration(self) -> None:
        path = self.root / "loop.json"
        await self.daemon.dispatch({
            "operation": "loop",
            "cwd": str(self.root),
            "argv": [
                "init",
                "--state",
                str(path),
                "--task",
                "inspect",
                "--event-note",
                "Inspect again",
                "--interval",
                "60",
                "--session",
                "s",
            ],
        })
        # Simulate a committed complete followed by a crash before registration.
        await self.daemon.state_commands.run("loop", ["complete", "--state", str(path), "--summary", "done"], self.root)
        state = json.loads(path.read_text())
        restored = waitd.WaitDaemon(self.root / "registry.json")
        await restored.restore()
        watch_id = state["watch_id"]
        self.assertIn(watch_id, restored.watchers)
        await restored.reconcile_loops()
        self.assertEqual(len(restored.tasks), 1)
        task = restored.tasks[watch_id]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_goal_monitor_is_linked_and_cancelled_with_goal(self) -> None:
        goal = self.root / "goal.json"
        goal.write_text(json.dumps({"status": "open", "thread": "s", "nodes": {"n": {"status": "running"}}}))
        path = self.root / "monitor.json"
        response = await self.daemon.dispatch({
            "operation": "loop",
            "cwd": str(self.root),
            "argv": [
                "init",
                "--state",
                str(path),
                "--task",
                "inspect",
                "--event-note",
                "Inspect again",
                "--interval",
                "60",
                "--session",
                "s",
                "--goal-state",
                str(goal),
                "--goal-node",
                "n",
            ],
        })
        self.assertEqual(response["code"], 0)
        self.assertEqual((await self.daemon.reconcile_loops())[0]["goal"]["node"], "n")
        goal.write_text(json.dumps({"status": "cancelled", "nodes": {"n": {"status": "cancelled"}}}))
        await self.daemon.reconcile_loops()
        self.assertEqual(json.loads(path.read_text())["status"], "cancelled")

    async def test_complete_registers_timer_and_delivers_without_manual_start(self) -> None:
        path = self.root / "loop.json"
        await self.daemon.dispatch({
            "operation": "loop",
            "cwd": str(self.root),
            "argv": [
                "init",
                "--state",
                str(path),
                "--label=--queue",
                "--task",
                "Inspect queue health and investigate changes since the previous run.",
                "--event-note=--inspect",
                "--interval",
                ".01",
                "--session",
                "s",
            ],
        })
        with patch.object(self.daemon, "_deliver", new_callable=AsyncMock, return_value=None) as deliver:
            response = await self.daemon.dispatch({
                "operation": "loop",
                "cwd": str(self.root),
                "argv": ["complete", "--state", str(path), "--summary", "done"],
            })
            watch_id = response["output"]["watch_id"]
            await asyncio.wait_for(self.daemon.tasks[watch_id], 2)
            self.assertEqual(self.daemon.watchers[watch_id]["result"]["event"], "exited")
            self.assertEqual(self.daemon.watchers[watch_id]["result"]["stdout"], "Ready\n")
            args, _ = waitd.runtime.parse_job_args(self.daemon.watchers[watch_id]["argv"])
            self.assertEqual(args.event_note, "--inspect")
            self.assertEqual(
                waitd.runtime.resume_message([args]),
                f"$wait loop resume {args.event_id[:8]} — --queue",
            )
            deliver.assert_awaited_once()

    async def test_submit_runs_watcher_and_persists_result(self) -> None:
        submitted = self.daemon.submit(self.watcher_argv("Ready"), str(self.root))
        watch_id = str(submitted["watch_id"])
        await asyncio.wait_for(self.daemon.tasks[watch_id], timeout=2)

        record = self.daemon.watchers[watch_id]
        self.assertEqual(record["state"], "completed")
        self.assertEqual(record["result"]["event"], "exited")
        self.assertEqual(json.loads((self.root / "watch.json").read_text())["event_id"], watch_id)
        await asyncio.sleep(0)
        self.assertNotIn(watch_id, self.daemon.tasks)

    async def test_cancel_interrupts_program_and_releases_lock(self) -> None:
        submitted = self.daemon.submit(self.watcher_argv("Waiting"), str(self.root))
        watch_id = str(submitted["watch_id"])
        await asyncio.sleep(0.1)

        cancelled = self.daemon.cancel(watch_id)
        await asyncio.wait_for(self.daemon.tasks[watch_id], timeout=2)

        self.assertEqual(cancelled["state"], "cancelled")
        with (self.root / "watch.lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    async def test_event_id_cannot_overwrite_a_finished_watch(self) -> None:
        argv = ["--event-id", "stable-id", *self.watcher_argv("Ready")]
        submitted = self.daemon.submit(argv, str(self.root))
        await asyncio.wait_for(self.daemon.tasks[str(submitted["watch_id"])], timeout=2)

        with self.assertRaisesRegex(ValueError, "already exists"):
            self.daemon.submit(argv, str(self.root))

    async def test_cancel_interrupts_goal_activation_sleep(self) -> None:
        state = self.root / "goal.json"
        state.write_text(
            json.dumps({
                "nodes": {
                    "deploy": {
                        "status": "running",
                        "wait": {
                            "watch_id": "watch-1",
                            "client": "codex",
                            "thread": "session-1",
                            "phase": "prepared",
                        },
                    }
                }
            }),
            encoding="utf-8",
        )
        args = argparse.Namespace(
            label="deployment",
            goal_state=state,
            goal_node="deploy",
            event_id="watch-1",
            client="codex",
            thread="session-1",
            log_file=self.root / "watch.json",
            lock_file=self.root / "watch.lock",
            startup_file=self.root / "watch.started.json",
            activation_timeout=60,
            activation_interval=60,
        )
        cancelled = asyncio.Event()
        activation = asyncio.create_task(self.daemon._activate_goal_wait(args, cancelled, time.time() + 60))
        await asyncio.sleep(0.01)
        cancelled.set()

        self.assertEqual(await asyncio.wait_for(activation, timeout=1), "cancelled")

    async def test_activation_uses_persisted_absolute_deadline(self) -> None:
        args = argparse.Namespace(
            label="deployment",
            goal_state=self.root / "goal.json",
            goal_node="deploy",
            event_id="watch-1",
            client="codex",
            thread="session-1",
            log_file=self.root / "watch.json",
            lock_file=self.root / "watch.lock",
            startup_file=self.root / "watch.started.json",
            activation_interval=60,
        )
        args.goal_state.write_text(
            json.dumps({
                "nodes": {
                    "deploy": {
                        "status": "running",
                        "wait": {
                            "watch_id": "watch-1",
                            "client": "codex",
                            "thread": "session-1",
                            "phase": "prepared",
                        },
                    }
                }
            }),
            encoding="utf-8",
        )

        outcome = await asyncio.wait_for(
            self.daemon._activate_goal_wait(args, asyncio.Event(), time.time() + 0.01),
            timeout=1,
        )

        self.assertEqual(outcome, "timeout")

    async def test_uncertain_delivery_is_not_replayed(self) -> None:
        log_file = self.root / "watch.json"
        args = argparse.Namespace(
            lock_file=self.root / "watch.lock",
            goal_state=None,
            log_file=log_file,
        )
        for notification in ("attempting", "unconfirmed"):
            with self.subTest(notification=notification):
                result = {"event": "exited", "event_id": "watch-1", "notification": notification, "notification_attempts": 1}
                record = {
                    "watch_id": "watch-1",
                    "cwd": str(self.root),
                    "state": "active",
                    "phase": "notifying",
                    "code": 0,
                    "result": result,
                }
                resumed, code = await self.daemon._watch(args, [], record, asyncio.Event())
                self.server.start_turn.assert_not_awaited()
                self.assertEqual(code, waitd.runtime.EXIT_NOTIFY_FAILED)
                self.assertEqual(resumed["notification"], "unconfirmed")
                self.assertEqual(record["phase"], "finalizing")

    async def test_awaiting_ack_resumes_without_query_or_delivery(self) -> None:
        state = self.root / "goal.json"
        state.write_text(
            json.dumps({
                "nodes": {
                    "deploy": {
                        "status": "waiting",
                        "wait": {
                            "watch_id": "watch-1",
                            "client": "codex",
                            "thread": "session-1",
                            "phase": "active",
                        },
                    }
                }
            }),
            encoding="utf-8",
        )
        args = argparse.Namespace(
            lock_file=self.root / "watch.lock",
            goal_state=state,
            goal_node="deploy",
            event_id="watch-1",
            client="codex",
            thread="session-1",
            log_file=self.root / "watch.json",
            activation_interval=60,
        )
        result = {
            "event": "exited",
            "event_id": "watch-1",
            "notification": "queued",
            "notification_attempts": 1,
            "delivered_at": time.time(),
        }
        record = {
            "watch_id": "watch-1",
            "cwd": str(self.root),
            "state": "active",
            "phase": "awaiting_ack",
            "wake_ack_deadline_at": time.time() + 0.01,
            "code": 0,
            "result": result,
        }

        resumed, code = await self.daemon._watch(
            args,
            [sys.executable, "-c", "raise SystemExit('must not run')"],
            record,
            asyncio.Event(),
        )

        self.assertEqual(code, 0)
        self.assertEqual(resumed, result)
        self.assertEqual(record["phase"], "finalizing")

    def test_registry_retains_only_recent_finished_watches(self) -> None:
        for index in range(waitd.MAX_FINISHED_WATCHES + 2):
            self.daemon.watchers[str(index)] = {"state": "completed", "updated_at": index}
        self.daemon.watchers["active"] = {"state": "active", "updated_at": 0}

        self.daemon.save()

        self.assertIn("active", self.daemon.watchers)
        self.assertEqual(len(self.daemon.watchers), waitd.MAX_FINISHED_WATCHES + 1)

    def test_invalid_registry_prevents_startup(self) -> None:
        registry = self.root / "invalid-registry.json"
        registry.write_text("not json", encoding="utf-8")

        with self.assertRaises(json.JSONDecodeError):
            waitd.WaitDaemon(registry)

    async def test_state_commands_run_through_service(self) -> None:
        goal_state = self.root / "goal.json"
        response = await self.daemon.dispatch(
            {
                "operation": "goal",
                "argv": [
                    "init",
                    "--state",
                    str(goal_state),
                    "--objective",
                    "ship safely",
                    "--session",
                    "session-1",
                ],
                "cwd": str(self.root),
            },
        )

        self.assertEqual(response["code"], 0)
        self.assertEqual(response["output"]["objective"], "ship safely")
        self.assertTrue(goal_state.exists())

        loop_state = self.root / "loop.json"
        response = await self.daemon.dispatch(
            {
                "operation": "loop",
                "argv": [
                    "init",
                    "--state",
                    str(loop_state),
                    "--task",
                    "inspect queue",
                    "--event-note",
                    "Inspect the queue again",
                    "--interval",
                    "60",
                    "--session",
                    "session-1",
                ],
                "cwd": str(self.root),
            },
        )

        self.assertEqual(response["code"], 0)
        self.assertEqual(response["output"]["task"], "inspect queue")
        self.assertTrue(loop_state.exists())

    def test_query_arguments_are_not_rewritten_as_coordination_paths(self) -> None:
        argv = ["--log-file", "watch.json", "--", "query", "--log-file", "remote.json"]
        self.assertEqual(
            waitd.absolute_wait_argv(argv, self.root),
            ["--log-file", str(self.root / "watch.json"), "--", "query", "--log-file", "remote.json"],
        )
