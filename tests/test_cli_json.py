from __future__ import annotations

import json
from datetime import datetime

from arc.cli import main
from arc.forge.types import ServiceSpec


def _service() -> ServiceSpec:
    return ServiceSpec(
        id="memory",
        name="ARC Memory",
        version="1.2.3",
        package="arc-memory",
        module="arc_memory.main",
        description="Persistent memory service",
        depends=["inference-runtime"],
    )


def test_list_json_returns_complete_service_specs(monkeypatch, capsys):
    class FakeForge:
        def list(self):
            return [_service()]

    monkeypatch.setattr(main.Forge, "from_env", lambda **_kwargs: FakeForge())

    main.list_services(json=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["services"][0]["id"] == "memory"
    assert payload["services"][0]["depends"] == ["inference-runtime"]


def test_native_list_json_includes_install_state_without_prompt(monkeypatch, capsys):
    service = _service()

    class FakeForge:
        def list_native(self):
            return [
                ("memory", "https://github.com/ARC-V2-AI/memory.git", service),
                ("notes", "https://github.com/ARC-V2-AI/notes.git", None),
            ]

    monkeypatch.setattr(main.Forge, "from_env", lambda **_kwargs: FakeForge())

    main.list_services(native=True, json=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["services"][0]["installed"] is True
    assert payload["services"][0]["service"]["id"] == "memory"
    assert payload["services"][1]["installed"] is False
    assert payload["services"][1]["version"] is None


def test_info_json_returns_service_spec(monkeypatch, capsys):
    class FakeForge:
        def info(self, service_id):
            assert service_id == "memory"
            return _service()

    monkeypatch.setattr(main.Forge, "from_env", lambda **_kwargs: FakeForge())

    main.info("memory", json=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["service"]["package"] == "arc-memory"


def test_status_json_returns_server_and_services(monkeypatch, capsys):
    async def fake_status():
        return {
            "ok": True,
            "server": {"pid": 123, "state": "running", "uptime_s": 12.5},
            "services": [{"id": "memory", "state": "running"}],
        }

    monkeypatch.setattr(main, "request_status", fake_status)

    main.status(json=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["running"] is True
    assert payload["server"]["pid"] == 123
    assert payload["services"][0]["id"] == "memory"


def test_status_json_reports_stopped_core(monkeypatch, capsys):
    async def missing_status():
        raise FileNotFoundError

    monkeypatch.setattr(main, "request_status", missing_status)

    main.status(json=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["running"] is False
    assert payload["server"] is None
    assert payload["services"] == []
