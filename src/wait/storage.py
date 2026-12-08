"""Project state paths, advisory locks, and durable file writes."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path

ATOMIC_WRITE_ATTEMPTS = 3


class StateError(ValueError):
    """Raised when a durable goal or loop state file is missing, invalid, or unwritable."""


def absolute_path(path: str | Path) -> Path:
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def canonical_path(path: str | Path) -> Path:
    return Path(os.path.realpath(absolute_path(path)).casefold())


def project_state_path(root: Path, mode: str, start: Path | None = None) -> Path:
    """Choose a unique state file, scoped to the nearest Git checkout."""
    project = (start or Path.cwd()).resolve()
    for candidate in (project, *project.parents):
        if (candidate / ".git").exists():
            project = candidate
            break
    name = (re.sub(r"[^A-Za-z0-9._-]+", "-", project.name).strip("-.") or "project")[:48]
    digest = hashlib.sha256(os.fspath(project).encode()).hexdigest()[:12]
    return root / f"{name}-{digest}" / f"{mode}-{uuid.uuid4().hex[:8]}.json"


def load_state_json(path: Path, error_type: type[StateError]) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise error_type(f"state file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise error_type(f"invalid state JSON: {exc}") from exc


def _retry_enoent(operation: Callable[[], None]) -> None:
    for attempt in range(ATOMIC_WRITE_ATTEMPTS):
        try:
            operation()
            return
        except OSError as exc:
            if exc.errno != errno.ENOENT or attempt + 1 == ATOMIC_WRITE_ATTEMPTS:
                raise
            time.sleep(0.01 * (attempt + 1))


def _atomic_write_text(path: Path, payload: str, directory_mode: int = 0o777) -> None:
    path.parent.mkdir(mode=directory_mode, parents=True, exist_ok=True)
    temporary: str | None
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        temporary = None
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary:
            with suppress(FileNotFoundError):
                os.unlink(temporary)


def atomic_write_text(path: Path, payload: str) -> None:
    _retry_enoent(lambda: _atomic_write_text(path, payload))


@contextmanager
def file_lock(path: Path) -> Generator[None, None, None]:
    """Block until an exclusive advisory lock on path's ``.lock`` sibling is held."""
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def atomic_write_json(path: Path, value: object) -> None:
    payload = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    def write() -> None:
        _atomic_write_text(path, payload, directory_mode=0o700)
        path.chmod(0o600)

    _retry_enoent(write)


def persist_result(path: Path | None, result: dict[str, object]) -> None:
    if path:
        payload = json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n"
        atomic_write_text(path, payload)
