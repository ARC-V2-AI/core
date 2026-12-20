from __future__ import annotations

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
