"""Wait service socket client, paths, and compatibility identity."""

from __future__ import annotations

import hashlib
import json
import os
import socket
from pathlib import Path

RUNTIME_DIR = Path(f"/tmp/wait-skill-{os.getuid()}")
SOCKET_PATH = RUNTIME_DIR / "waitd.sock"
REGISTRY_PATH = RUNTIME_DIR / "registry.json"
PROTOCOL_VERSION = 1
STATE_COMMANDS = ("goal", "loop")


def source_fingerprint() -> str:
    digest = hashlib.sha256()
    package = Path(__file__).resolve().parent
    sources = [package.parent / "worker.py", package.parent / "requirements.txt", *sorted(package.rglob("*.py"))]
    for path in sources:
        digest.update(path.relative_to(package.parent).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


SERVICE_FINGERPRINT = source_fingerprint()


def request(
    payload: dict[str, object],
    socket_path: Path = SOCKET_PATH,
    timeout: float = 5.0,
) -> dict[str, object]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(os.fspath(socket_path))
        client.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode())
        response = bytearray()
        while not response.endswith(b"\n"):
            chunk = client.recv(65536)
            if not chunk:
                break
            response.extend(chunk)
    value = json.loads(response)
    if not isinstance(value, dict):
        raise TypeError("waitd returned an invalid response")
    return value
