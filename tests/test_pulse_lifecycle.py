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


def test_service_startup_retries_only_after_process_exits_before_ready(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from arc.pulse.manager import ServiceManager
    from arc.foundation.service import ServiceState

    class FakeProcess:
        def __init__(self):
            self.closed = False

        def is_alive(self):
            return False

        def close(self):
            self.closed = True

    manager = ServiceManager(
        registry=SimpleNamespace(),
        runtime_python=tmp_path / "python",
    )
    starts = []
    waits = []
    processes = []

    async def fake_start(service):
        process = FakeProcess()
        processes.append(process)
        service.process = process
        service.pid = 1000 + len(processes)
        service.state = ServiceState.RUNNING
        starts.append(service.pid)

    async def fake_wait_ready(service):
        waits.append(service.pid)
        if len(waits) == 1:
            service.state = ServiceState.FAILED
            raise RuntimeError("Handshake failed: connection reset by peer")

    manager.start = fake_start
    manager.wait_ready = fake_wait_ready
    service = SimpleNamespace(
        config=SimpleNamespace(name="inference-runtime"),
        process=None,
        pid=None,
        state=ServiceState.STOPPED,
        last_error=None,
    )

    asyncio.run(manager._start_and_wait(service, wait_on_deps=True))

    assert len(starts) == 2
    assert len(waits) == 2
    assert processes[0].closed is True
    assert service.process is processes[1]
    assert service.state is ServiceState.RUNNING


def test_service_startup_does_not_restart_a_live_slow_process(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from arc.pulse.manager import ServiceManager
    from arc.foundation.service import ServiceState

    class FakeProcess:
        def __init__(self):
            self.closed = False

        def is_alive(self):
            return True

        def close(self):
            self.closed = True

    manager = ServiceManager(
        registry=SimpleNamespace(),
        runtime_python=tmp_path / "python",
    )
    process = FakeProcess()
    starts = []

    async def fake_start(service):
        starts.append(True)
        service.process = process
        service.pid = 1234

    async def fake_wait_ready(service):
        raise TimeoutError("service still loading")

    manager.start = fake_start
    manager.wait_ready = fake_wait_ready
    service = SimpleNamespace(
        config=SimpleNamespace(name="inference-runtime"),
        process=None,
        pid=None,
        state=ServiceState.RUNNING,
        last_error=None,
    )

    with pytest.raises(TimeoutError, match="still loading"):
        asyncio.run(manager._start_and_wait(service, wait_on_deps=True))

    assert len(starts) == 1
    assert process.closed is False
    assert service.process is process
