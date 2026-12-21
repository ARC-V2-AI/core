from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from arc.pulse.pulse import Pulse


@pytest.mark.asyncio
async def test_supervisor_returns_immediately_when_shutdown_is_requested():
    pulse = Pulse.__new__(Pulse)
    import asyncio
    pulse._shutdown_event = asyncio.Event()
    pulse._shutdown_event.set()

    await pulse.supervise(poll_interval=0.01)


@pytest.mark.asyncio
async def test_shutdown_is_idempotent(monkeypatch, tmp_path):
    import asyncio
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
    assert "ARC_COMMUNICATION_SOCKET" not in __import__("os").environ
