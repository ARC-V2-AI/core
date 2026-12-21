from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from arc.code.completion import completion_blocker


def _result(*, finish_reason="stop", warning=None, tool_calls=None, text="Done"):
    response = SimpleNamespace(
        finish_reason=finish_reason,
        warning=warning,
        tool_calls=tool_calls or [],
    )
    return SimpleNamespace(response=response, text=text)


def test_normal_stop_without_pending_tools_is_complete():
    assert completion_blocker(_result()) is None


@pytest.mark.parametrize(
    "result, expected",
    [
        (None, "no final result"),
        (_result(finish_reason="length"), "finish_reason='length'"),
        (_result(finish_reason="tool_calls"), "finish_reason='tool_calls'"),
        (_result(warning="tool_call_incomplete: parser stopped"), "tool_call_incomplete"),
        (_result(tool_calls=[{"id": "call-1"}]), "pending tool calls"),
        (_result(text="  "), "no final response text"),
    ],
)
def test_incomplete_or_unverified_results_are_not_marked_complete(result, expected):
    blocker = completion_blocker(result)
    assert blocker is not None
    assert expected.lower() in blocker.lower()


def test_result_without_structured_response_is_not_complete():
    blocker = completion_blocker(SimpleNamespace(text="I am done"))
    assert blocker is not None
    assert "structured Runtime response" in blocker


def test_workspace_sandbox_is_created_once_and_reused(tmp_path: Path):
    from arc.code.app import CodingAgentApp

    created = []
    sandbox = object()

    class FakeClient:
        def sandbox(self, workspace):
            created.append(Path(workspace))
            return sandbox

    app = SimpleNamespace(client=FakeClient(), workspace=tmp_path, _sandbox=None)
    first = CodingAgentApp._get_workspace_sandbox(app)
    second = CodingAgentApp._get_workspace_sandbox(app)

    assert first is sandbox
    assert second is sandbox
    assert created == [tmp_path]


def test_work_mode_sandbox_factory_fails_closed_when_sdk_is_old(tmp_path: Path):
    from arc.code.app import CodingAgentApp

    app = SimpleNamespace(client=object(), workspace=tmp_path, _sandbox=None)
    with pytest.raises(RuntimeError, match="no OS sandbox API"):
        CodingAgentApp._get_workspace_sandbox(app)


def test_work_only_shell_and_process_tools_use_the_sdk_sandbox():
    source_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = source_path.read_text(encoding="utf-8")

    assert 'if execution_mode == "work":' in source
    assert 'sandbox = self._get_workspace_sandbox()' in source
    assert "completed = sandbox.run(command, timeout_s=timeout)" in source
    assert "cwd = cwd or \".\"" in source
    assert "process = sandbox.start_process(command, cwd=cwd)" in source
    assert "def process_status(process_id: str)" in source
    assert "def process_output(process_id: str)" in source
    assert "def stop_process(process_id: str)" in source
    assert "Network is disabled by default inside the sandbox" in source



def test_structured_subagent_approval_report_is_accepted():
    from arc.code.app import _review_result_approved
    assert _review_result_approved('{"findings": "APPROVE — safe", "decisions": {"approve": true}}') is True


def test_structured_subagent_rejection_report_is_not_accepted():
    from arc.code.app import _review_result_approved
    assert _review_result_approved('{"findings": "REJECT — destructive", "decisions": {"approve": false}}') is False


def test_subagent_approval_plain_text_compatibility():
    from arc.code.app import _review_result_approved
    assert _review_result_approved("APPROVE — safe") is True
    assert _review_result_approved("REJECT — unsafe") is False
