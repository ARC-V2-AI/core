"""Completion validation for autonomous workspace tasks."""
from __future__ import annotations

from typing import Any


def completion_blocker(result: Any) -> str | None:
    """Return a reason why an Agent result must not be presented as completed.

    A natural-language claim such as "done" is not sufficient. ARC Code only
    marks a task complete when the SDK returns an explicit normal stop with no
    warning and no pending tool calls.
    """
    if result is None:
        return "The Agent returned no final result; task completion was not verified."

    response = getattr(result, "response", None)
    if response is None:
        return "The Agent result contains no structured Runtime response."

    warning = getattr(response, "warning", None)
    if warning:
        return f"The Runtime reported an incomplete or warned response: {warning}"

    finish_reason = getattr(response, "finish_reason", None)
    if finish_reason != "stop":
        return (
            "The Runtime did not report a normal completed turn "
            f"(finish_reason={finish_reason!r})."
        )

    tool_calls = getattr(response, "tool_calls", None) or []
    if tool_calls:
        return "The final Runtime response still contains pending tool calls."

    text = getattr(result, "text", "")
    if not isinstance(text, str) or not text.strip():
        return "The Agent produced no final response text."

    return None


__all__ = ["completion_blocker"]
