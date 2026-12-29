from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from arc.foundation.service import ServiceConfig, ServiceInstance, ServiceState
from arc.pulse.pulse import Pulse
from arc.pulse.registry import ServiceRegistry


class _AliveProcess:
    def is_alive(self) -> bool:
        return True


def _pulse_with_services(*services: ServiceInstance):
    pulse = Pulse.__new__(Pulse)
    registry = ServiceRegistry()
    for service in services:
        registry.add(service)
    registry._dependency_tree.append([service.config.name for service in services])
    pulse._service_registry = registry
    pulse._service_manager = SimpleNamespace(
        start=AsyncMock(),
        wait_ready=AsyncMock(),
        restart=AsyncMock(),
        check=Mock(),
    )
    return pulse


def test_start_service_starts_missing_dependencies_first():
    runtime = ServiceInstance(ServiceConfig(name="runtime", module="runtime"))
    inference = ServiceInstance(
        ServiceConfig(name="inference", module="inference", depends_on=["runtime"])
    )
    agent = ServiceInstance(
        ServiceConfig(name="agent", module="agent", depends_on=["inference"])
    )
    pulse = _pulse_with_services(runtime, inference, agent)

    async def start(service):
        service.state = ServiceState.RUNNING
        service.pid = 1234

    async def wait_ready(service):
        service.state = ServiceState.RUNNING

    pulse._service_manager.start.side_effect = start
    pulse._service_manager.wait_ready.side_effect = wait_ready

    response = asyncio.run(pulse._start_service("agent"))

    assert response["ok"] is True
    assert response["started_dependencies"] == ["runtime", "inference"]
    assert [call.args[0].config.name for call in pulse._service_manager.start.await_args_list] == [
        "runtime",
        "inference",
        "agent",
    ]


def test_start_service_does_not_restart_already_running_dependencies():
    runtime = ServiceInstance(ServiceConfig(name="runtime", module="runtime"))
    runtime.process = _AliveProcess()
    agent = ServiceInstance(
        ServiceConfig(name="agent", module="agent", depends_on=["runtime"])
    )
    pulse = _pulse_with_services(runtime, agent)

    async def start(service):
        service.state = ServiceState.RUNNING
        service.pid = 1234

    async def wait_ready(service):
        service.state = ServiceState.RUNNING

    pulse._service_manager.start.side_effect = start
    pulse._service_manager.wait_ready.side_effect = wait_ready

    response = asyncio.run(pulse._start_service("agent"))

    assert response["ok"] is True
    assert response["started_dependencies"] == []
    assert [call.args[0].config.name for call in pulse._service_manager.start.await_args_list] == [
        "agent",
    ]


def test_restart_service_rejects_running_dependants():
    runtime = ServiceInstance(ServiceConfig(name="runtime", module="runtime"))
    runtime.process = _AliveProcess()
    agent = ServiceInstance(
        ServiceConfig(name="agent", module="agent", depends_on=["runtime"])
    )
    agent.process = _AliveProcess()
    pulse = _pulse_with_services(runtime, agent)

    response = asyncio.run(pulse._restart_service("runtime"))

    assert response["ok"] is False
    assert "agent" in response["error"]
    pulse._service_manager.restart.assert_not_awaited()


def test_restart_service_restarts_when_no_dependants_are_running():
    runtime = ServiceInstance(ServiceConfig(name="runtime", module="runtime"))
    pulse = _pulse_with_services(runtime)

    async def restart(service):
        service.state = ServiceState.RUNNING
        service.pid = 4321

    pulse._service_manager.restart.side_effect = restart

    response = asyncio.run(pulse._restart_service("runtime"))

    assert response == {
        "ok": True,
        "service": "runtime",
        "state": "running",
        "pid": 4321,
    }
    pulse._service_manager.restart.assert_awaited_once_with(runtime)
