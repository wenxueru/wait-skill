#!/usr/bin/env python3
"""Start a wake turn on the owning Codex app-server without a Desktop client."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Self
from urllib.parse import urlsplit

from websockets.asyncio.client import ClientConnection, connect, unix_connect
from websockets.exceptions import WebSocketException

from .. import runtime

MAX_MESSAGE_BYTES = 8 * 1024 * 1024


class RpcError(ValueError):
    """An explicit app-server rejection; no successful start was acknowledged."""


class Unconfirmed(ValueError):
    """A turn may have started; automatically sending it again is unsafe."""


class AppServer:
    """Small bounded JSON-RPC client over Unix, WS, or TLS WebSockets."""

    def __init__(self, remote: str, timeout: float, token_env: str | None = None) -> None:
        self.deadline = time.monotonic() + timeout
        self.connection: ClientConnection
        self.request_id = 0
        self.remote = runtime.resolve_codex_remote(remote)
        self.token_env = token_env

    def remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Codex delivery deadline exceeded")
        return remaining

    async def __aenter__(self) -> Self:
        headers = {}
        if self.token_env:
            token = os.environ.get(self.token_env, "")
            if not token or any(character in token for character in "\r\n"):
                raise ValueError("Codex bearer-token environment variable is missing or invalid")
            headers["Authorization"] = f"Bearer {token}"
        options = {
            "additional_headers": headers,
            "compression": None,
            "proxy": None,
            "open_timeout": self.remaining(),
            "ping_interval": None,
            "close_timeout": 0,
            "max_size": MAX_MESSAGE_BYTES,
        }
        if self.remote.startswith("unix://"):
            self.connection = await unix_connect(self.remote.removeprefix("unix://"), **options)
        else:
            url = urlsplit(self.remote)
            if not url.hostname or url.username or url.password or url.fragment or url.query:
                raise ValueError("invalid Codex endpoint; use an environment variable for authentication")
            self.connection = await connect(self.remote, **options)
        try:
            await self.call("initialize", {"clientInfo": {"name": "wait_skill", "title": "Wait", "version": "2.0.0"}})
            await self.send({"method": "initialized", "params": {}})
        except BaseException:
            await self.connection.close()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.connection.close()

    async def send(self, message: dict) -> None:
        payload = json.dumps(message, ensure_ascii=False).encode()
        if len(payload) > MAX_MESSAGE_BYTES:
            raise ValueError("oversized WebSocket message")
        async with asyncio.timeout(self.remaining()):
            await self.connection.send(payload, text=True)

    async def receive(self) -> dict:
        async with asyncio.timeout(self.remaining()):
            payload = await self.connection.recv()
        if not isinstance(payload, str):
            raise TypeError("expected a JSON WebSocket text message")
        message = json.loads(payload)
        if not isinstance(message, dict):
            raise TypeError("invalid app-server JSON-RPC message")
        return message

    async def call(self, method: str, params: dict) -> dict:
        self.request_id += 1
        request_id = self.request_id
        await self.send({"id": request_id, "method": method, "params": params})
        while True:
            message = await self.receive()
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise RpcError(f"{method} rejected: {message['error']}")
                result = message.get("result")
                if not isinstance(result, dict):
                    raise ValueError("invalid app-server RPC response")
                return result
            if "id" in message and "method" in message:
                # Delivery never answers approval, tool, or user-input requests.
                raise OSError("app-server requested client interaction during wake delivery")

    async def read_thread(self, session: str) -> dict:
        thread = (await self.call("thread/read", {"threadId": session}))["thread"]
        if not isinstance(thread, dict) or thread.get("id") != session:
            raise ValueError("app-server returned a different thread")
        return thread

    async def batch_limit(self, thread: dict) -> int:
        """Read the target project's subagent limit on the delivery connection."""
        if thread.get("cwd"):
            try:
                response = await self.call("config/read", {"cwd": thread["cwd"], "includeLayers": False})
            except RpcError:
                return 1
            agents = response.get("config", {}).get("agents")
            if isinstance(agents, dict):
                limit = agents.get("max_concurrent_threads_per_session") or agents.get("max_threads")
                if isinstance(limit, int) and limit > 0:
                    return limit
        return 1

    async def ready_thread(self, session: str) -> dict:
        thread = await self.read_thread(session)
        if thread["status"]["type"] == "notLoaded":
            thread = (await self.call("thread/resume", {"threadId": session, "excludeTurns": True}))["thread"]
            if not isinstance(thread, dict) or thread.get("id") != session:
                raise ValueError("app-server resumed a different thread")
        return thread

    async def start_turn(self, session: str, message: str) -> dict:
        # Never override model, working directory, sandbox, approval policy, or instructions.
        # Once this request may have been sent, transport failures are ambiguous.
        try:
            result = await self.call("turn/start", {"threadId": session, "input": [{"type": "text", "text": message}]})
            turn = result["turn"]
            if (
                not isinstance(turn, dict)
                or not isinstance(turn.get("id"), str)
                or not turn["id"]
                or turn.get("status") not in {"inProgress", "completed"}
            ):
                raise ValueError("turn/start did not confirm a running turn")
        except RpcError:
            raise
        except (OSError, WebSocketException, ValueError, KeyError, TypeError) as exc:
            raise Unconfirmed("Codex turn/start acknowledgement lost; inspect the original thread before retrying") from exc
        return {"status": "started", "thread_id": session, "turn_id": turn["id"]}


PrepareMessage = Callable[[AppServer, dict], Awaitable[str | None]]


async def wake(
    remote: str, session: str, message: str | PrepareMessage, timeout: float, token_env: str | None = None
) -> tuple[dict, int]:
    async with AppServer(remote, timeout, token_env) as server:
        thread = await server.ready_thread(session)
        status = thread["status"]["type"]
        if status == "active":
            return {"status": "busy", "thread_id": session}, runtime.EXIT_NOTIFY_BUSY
        if status != "idle":
            raise RpcError(f"cannot wake thread in status {status!r}")
        if callable(message):
            message = await message(server, thread)
            if message is None:
                return {"status": "cancelled"}, runtime.EXIT_ACTIVATION_CANCELLED
        return await server.start_turn(session, message), 0


async def notify(
    remote: str, session: str, message: str | PrepareMessage, timeout: float, token_env: str | None
) -> tuple[int, str, str]:
    """Use the same delivery outcomes for waitd and the standalone worker."""
    try:
        result, code = await wake(remote, session, message, timeout, token_env)
    except Unconfirmed as exc:
        return runtime.EXIT_NOTIFY_UNCONFIRMED, "", str(exc)
    except (OSError, WebSocketException):
        return runtime.EXIT_NOTIFY_FAILED, "", "notification_unavailable: cannot connect to Codex app-server"
    except (ValueError, KeyError, TypeError) as exc:
        return runtime.EXIT_NOTIFY_REJECTED, "", str(exc)
    return code, json.dumps(result), ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--remote", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--remote-auth-token-env")
    parser.add_argument("--timeout", type=runtime.positive_number, default=50.0)
    parser.add_argument("--message", required=True)
    args = parser.parse_args(argv)
    code, output, error = asyncio.run(notify(args.remote, args.session, args.message, args.timeout, args.remote_auth_token_env))
    if error:
        print(error, file=sys.stderr)
    else:
        print(output)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
