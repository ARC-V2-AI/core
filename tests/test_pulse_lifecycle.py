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
