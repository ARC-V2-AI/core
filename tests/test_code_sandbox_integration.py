from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from arc.code.app import CodingAgentApp


def test_workspace_sandbox_is_created_once_and_reused(tmp_path: Path):
    created = []
    sandbox = object()

    class FakeClient:
        def sandbox(self, workspace, **options):
            created.append((Path(workspace), options))
            return sandbox

    app = SimpleNamespace(client=FakeClient(), workspace=tmp_path, _sandbox=None)

    first = CodingAgentApp._get_workspace_sandbox(app)
    second = CodingAgentApp._get_workspace_sandbox(app)

    assert first is sandbox
    assert second is sandbox
    assert created == [(tmp_path, {})]


def test_work_mode_sandbox_factory_fails_closed_when_sdk_is_old(tmp_path: Path):
    app = SimpleNamespace(client=object(), workspace=tmp_path, _sandbox=None)

    with pytest.raises(RuntimeError, match="OS sandbox API"):
        CodingAgentApp._get_workspace_sandbox(app)


def test_work_only_shell_and_process_tools_use_the_sdk_sandbox():
    source_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = source_path.read_text(encoding="utf-8")

    assert 'if execution_mode == "work":' in source
    assert 'sandbox = self._get_workspace_sandbox()' in source
    assert "completed = sandbox.run(command, timeout_s=timeout)" in source
    assert "cwd = cwd or \".\"" in source
    assert 'cwd[len("/workspace/"):]' in source
    assert "process = sandbox.start_process(command, cwd=cwd)" in source
    assert "def process_status(process_id: str)" in source
    assert "def process_output(process_id: str)" in source
    assert "def stop_process(process_id: str)" in source
    assert "Shell and long-running processes run through the SDK bubblewrap sandbox" in source



def test_workspace_sandbox_can_explicitly_share_network(tmp_path: Path):
    calls = []

    class FakeClient:
        def sandbox(self, workspace, **options):
            calls.append((Path(workspace), options))
            return object()

    app = SimpleNamespace(
        client=FakeClient(),
        workspace=tmp_path,
        _sandbox=None,
        _sandbox_network=None,
        _current_settings={"share_network": True},
    )
    sandbox = CodingAgentApp._get_workspace_sandbox(app)

    assert sandbox is not None
    assert calls == [(tmp_path, {"share_network": True})]
    assert app._sandbox_network is True



def test_network_switch_updates_sandbox_policy_for_the_active_turn():
    source_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = source_path.read_text(encoding="utf-8")
    assert 'if switch_id == "share-network":' in source
    assert 'self._current_settings["share_network"] = bool(event.value)' in source
    assert "an already-running process keeps its namespace" in source
