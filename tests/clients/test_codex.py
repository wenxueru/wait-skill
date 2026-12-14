from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from websockets.asyncio.server import serve, unix_serve
from websockets.exceptions import ConnectionClosed

from tests import SRC
from wait.clients import codex
from wait.service import daemon as waitd


class CodexDeliveryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.socket = self.root / "codex.sock"
        self.status = "idle"
        self.agents = {"max_concurrent_threads_per_session": 2}
        self.calls = []
        self.starts = []
        self.headers = []
        self.drop_ack = False
        self.reject_start = False
        self.bad_handshake = False
        self.fragment = False
        self.server = await unix_serve(self.serve, self.socket, process_response=self.handshake)

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()
        self.temp.cleanup()

    def handshake(self, connection, request, response):
        if self.bad_handshake:
            del response.headers["Sec-WebSocket-Accept"]
            response.headers["Sec-WebSocket-Accept"] = "wrong"
        return response

    async def respond(self, connection, message):
        payload = json.dumps(message)
        if self.fragment:

            async def pieces():
                yield payload[:8]
                await connection.ping()
                yield payload[8:]

            await connection.send(pieces())
        else:
            await connection.send(payload)

    async def serve(self, connection):
        self.headers.append(connection.request.headers)
        try:
            async for payload in connection:
                request = json.loads(payload)
                method = request["method"]
                self.calls.append(request)
                if "id" not in request:
                    continue
                if method == "thread/read":
                    result = {"thread": {"id": "session", "cwd": "/project", "status": {"type": self.status}}}
                elif method == "config/read":
                    result = {"config": {"agents": self.agents}}
                elif method == "thread/resume":
                    result = {"thread": {"id": "session", "status": {"type": "idle"}}}
                elif method == "turn/start":
                    if self.reject_start:
                        await self.respond(connection, {"id": request["id"], "error": {"code": -32602, "message": "rejected"}})
                        continue
                    self.starts.append(request["params"])
                    if self.drop_ack:
                        return
                    result = {"turn": {"id": f"turn-{len(self.starts)}", "status": "inProgress"}}
                else:
                    result = {}
                # Notifications can arrive before the matching RPC response.
                await self.respond(connection, {"method": "thread/status/changed", "params": {}})
                await self.respond(connection, {"id": request["id"], "result": result})
        except ConnectionClosed:
            pass

    async def invoke(self, *extra, remote=None, env=None):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(SRC / "worker.py"),
            "codex",
            "--remote",
            remote or f"unix://{self.socket}",
            "--session",
            "session",
            "--timeout",
            "2",
            *extra,
            "--message",
            "$wait resume event-1 — Recheck state",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), 5)
        return process.returncode, stdout.decode(), stderr.decode()

    async def test_starts_original_thread_without_desktop_or_queue_consumer(self):
        code, stdout, stderr = await self.invoke()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["turn_id"], "turn-1")
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(
            self.starts[0], {"threadId": "session", "input": [{"type": "text", "text": "$wait resume event-1 — Recheck state"}]}
        )
        self.assertNotIn("thread/resume", [call["method"] for call in self.calls])

    async def test_unloaded_thread_resumed_without_setting_overrides(self):
        self.status = "notLoaded"
        code, _, stderr = await self.invoke()
        self.assertEqual(code, 0, stderr)
        resume = next(call for call in self.calls if call["method"] == "thread/resume")
        self.assertEqual(resume["params"], {"threadId": "session", "excludeTurns": True})

    async def test_session_limit_uses_target_project_and_handles_older_configs(self):
        async with codex.AppServer(f"unix://{self.socket}", 2) as server:
            thread = await server.ready_thread("session")
            for agents, limit in (({"max_threads": 3}, 3), ({}, 1), ({"max_concurrent_threads_per_session": 12}, 12)):
                self.agents = agents
                self.assertEqual(await server.batch_limit(thread), limit)
                self.assertEqual(self.calls[-1]["params"], {"cwd": "/project", "includeLayers": False})

    async def test_restore_batches_pending_events_and_keeps_individual_receipts(self):
        registry = self.root / "registry.json"
        daemon = waitd.WaitDaemon(registry)
        with patch.object(daemon, "_schedule"):
            for name in ("job-sync", "job-sync-002", "sync-end"):
                await asyncio.to_thread(
                    daemon.submit,
                    [
                        "--session",
                        "session",
                        "--remote",
                        f"unix://{self.socket}",
                        "--label",
                        name,
                        "--event-id",
                        name,
                        "--",
                        "true",
                    ],
                    str(self.root),
                )
                daemon.watchers[name].update(
                    cwd=str(self.root / "removed") if name == "job-sync" else str(self.root),
                    phase="notifying",
                    code=0,
                    result={"notification": "pending", "event": "exited", "event_id": name, "stdout": name},
                )
            daemon.save()
        restored = waitd.WaitDaemon(registry)
        await restored.restore()
        await asyncio.wait_for(asyncio.gather(*restored.tasks.values()), 5)
        self.assertEqual(
            [start["input"][0]["text"] for start in self.starts],
            [
                "$wait resume — 2 events\n- wait job-sync — job-sync\n- wait job-sync-002 — job-sync-002",
                "$wait resume sync-end — sync-end",
            ],
        )
        self.assertEqual(sum(call["method"] == "config/read" for call in self.calls), 1)
        self.assertEqual(sum(call["method"] == "thread/read" for call in self.calls), 2)
        saved = waitd.WaitDaemon(registry)
        for name, record in saved.watchers.items():
            self.assertEqual(saved.show(name)["resume"]["event_id"], name)
            result = record["result"]
            self.assertEqual(result["notification"], "started")
            self.assertEqual(result["notification_attempts"], 1)
            self.assertEqual(result["stdout"], name)
            self.assertEqual(json.loads(result["notification_stdout"])["turn_id"], "turn-2" if name == "sync-end" else "turn-1")

    async def test_busy_thread_is_not_steered_or_started(self):
        self.status = "active"
        code, stdout, _ = await self.invoke()
        self.assertEqual(code, 75)
        self.assertEqual(json.loads(stdout)["status"], "busy")
        self.assertFalse(self.starts)

    async def test_lost_start_acknowledgement_is_unconfirmed(self):
        self.drop_ack = True
        code, _, stderr = await self.invoke()
        self.assertEqual(code, 71, stderr)
        self.assertIn("acknowledgement lost", stderr)
        self.assertEqual(len(self.starts), 1)

    async def test_explicit_rpc_rejection_is_not_success(self):
        self.reject_start = True
        code, _, stderr = await self.invoke()
        self.assertEqual(code, 2)
        self.assertIn("turn/start rejected", stderr)
        self.assertFalse(self.starts)

    async def test_fragmented_messages_and_ping_are_supported(self):
        self.fragment = True
        code, _, stderr = await self.invoke()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.starts), 1)

    async def test_invalid_handshake_cannot_start_a_turn(self):
        self.bad_handshake = True
        code, _, stderr = await self.invoke()
        self.assertEqual(code, 70, stderr)
        self.assertFalse(self.starts)

    @asynccontextmanager
    async def tcp_endpoint(self, port: int = 0) -> AsyncGenerator[str, None]:
        async with serve(self.serve, "127.0.0.1", port) as server:
            port = server.sockets[0].getsockname()[1]
            yield f"ws://127.0.0.1:{port}"

    async def test_tcp_websocket_and_token_from_environment(self) -> None:
        async with self.tcp_endpoint() as remote:
            code, stdout, stderr = await self.invoke(
                "--remote-auth-token-env",
                "WAIT_TEST_TOKEN",
                remote=remote,
                env={**os.environ, "WAIT_TEST_TOKEN": "test-secret"},
            )
            self.assertEqual(code, 0, stderr)
            self.assertEqual(self.headers[-1]["Authorization"], "Bearer test-secret")
            self.assertNotIn("test-secret", stdout + stderr)

    async def test_waitd_delivers_saved_result_when_tcp_app_server_returns(self) -> None:
        daemon = waitd.WaitDaemon(self.root / "registry.json")
        async with self.tcp_endpoint() as remote:
            port = int(remote.rsplit(":", 1)[1])
        submitted = daemon.submit(
            [
                "--label",
                "headless",
                "--session",
                "session",
                "--event-note",
                "Recheck the saved state",
                "--remote",
                remote,
                "--notification-retry-interval",
                "0.05",
                "--",
                sys.executable,
                "-c",
                "print('Ready')",
            ],
            str(self.root),
        )
        watch_id = submitted["watch_id"]
        record = daemon.watchers[watch_id]
        async with asyncio.timeout(5):
            while record.get("result", {}).get("notification") != "notification_unavailable_retrying":
                await daemon.changed.wait()
        self.assertFalse(self.starts)
        self.assertEqual(json.loads(await asyncio.to_thread(Path(submitted["log_file"]).read_text))["stdout"], "Ready\n")
        async with self.tcp_endpoint(port):
            await asyncio.wait_for(daemon.tasks[watch_id], 5)
        self.assertEqual(record["result"]["notification"], "started")
        self.assertEqual(len(self.starts), 1)
        self.assertIn(watch_id[:8], self.starts[0]["input"][0]["text"])
