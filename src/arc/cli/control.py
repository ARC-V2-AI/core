from __future__ import annotations

import asyncio
import fcntl
import json
import os
import time
from pathlib import Path
from typing import Any

from arc.foundation.constants import ARC_DIR, CONTROL_SOCKET

BOOT_LOCK_PATH = ARC_DIR / ".pulse.lock"


async def request_control(command: str, *, timeout: float = 5.0, **parameters: Any) -> dict[str, Any]:
    """Send one newline-delimited JSON command to the local Pulse socket."""
    reader, writer = await asyncio.wait_for(
        asyncio.open_unix_connection(str(CONTROL_SOCKET)),
        timeout=timeout,
    )
    try:
        payload = {"command": command, **parameters}
        writer.write((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
        await asyncio.wait_for(writer.drain(), timeout=timeout)
        data = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not data:
            raise ConnectionError("ARC Pulse closed the control socket without a response.")
        response = json.loads(data)
        if not isinstance(response, dict):
            raise ValueError("ARC Pulse returned an invalid control response.")
        return response
    finally:
        writer.close()
        await writer.wait_closed()


def boot_lock_is_held() -> bool:
    """Check whether an ARC Core process currently owns the supervisor lock."""
    if not BOOT_LOCK_PATH.exists():
        return False
    try:
        descriptor = os.open(BOOT_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            return False
    finally:
        os.close(descriptor)


def wait_for_shutdown(timeout: float = 30.0) -> bool:
    """Wait until Pulse releases its process-wide boot lock."""
    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        if not boot_lock_is_held():
            return True
        time.sleep(0.1)
    return not boot_lock_is_held()
