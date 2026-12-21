from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock

import pytest

from arc.pulse.pulse import Pulse


def test_supervisor_returns_immediately_when_shutdown_is_requested():
    async def run():
        pulse = Pulse.__new__(Pulse)
        pulse._shutdown_event = asyncio.Event()
        pulse._shutdown_event.set()
        await pulse.supervise(poll_interval=0.01)

    asyncio.run(run())


def test_shutdown_is_idempotent(monkeypatch, tmp_path):
    async def run():
        import arc.pulse.pulse as pulse_module

        pulse = Pulse.__new__(Pulse)
        pulse._shutdown_event = asyncio.Event()
        pulse._shutdown_complete = False
        pulse._service_manager = type("Manager", (), {"stop_all": AsyncMock()})()
        pulse._communication_broker = None
        pulse._control_server = None
        pulse._previous_communication_socket = None
        monkeypatch.setattr(pulse_module, "CONTROL_SOCKET", tmp_path / "arc.sock")
        monkeypatch.setenv("ARC_COMMUNICATION_SOCKET", "before")

        await pulse.shutdown()
        await pulse.shutdown()

        pulse._service_manager.stop_all.assert_awaited_once()
        assert pulse._shutdown_event.is_set()
        assert pulse._shutdown_complete is True
        assert "ARC_COMMUNICATION_SOCKET" not in os.environ

    asyncio.run(run())



def test_control_client_disconnect_during_response_is_not_a_pulse_error():
    import json

    class _Reader:
        async def readline(self):
            return json.dumps({"command": "status"}).encode() + b"\n"

    class _Writer:
        def __init__(self):
            self.closed = False

        def write(self, data):
            return None

        async def drain(self):
            raise ConnectionResetError("client went away")

        def close(self):
            self.closed = True

        async def wait_closed(self):
            raise BrokenPipeError("socket already closed")

    async def run():
        pulse = Pulse.__new__(Pulse)
        pulse._status_response = AsyncMock(return_value={"ok": True})
        writer = _Writer()
        await pulse._handle_control_client(_Reader(), writer)
        assert writer.closed

    asyncio.run(run())
