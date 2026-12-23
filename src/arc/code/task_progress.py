"""Deterministic task phase helpers for ARC Code.

These labels are owned by the harness. They are inferred from completed tool
intent, not from model-generated progress percentages.
"""
from __future__ import annotations

import re
from typing import Any


TASK_PHASE_LABELS = {
    "understand": "UNDERSTAND",
    "discover": "DISCOVER",
    "plan": "PLAN",
    "setup": "SETUP",
    "implement": "IMPLEMENT",
    "test": "TEST",
    "preview": "PREVIEW",
    "verify": "VERIFY",
    "waiting": "WAITING",
    "finish": "FINISH",
    "blocked": "BLOCKED",
}


def phase_for_tool(name: str, arguments: dict[str, Any] | None = None) -> str | None:
    """Map known tool intents to stable harness-owned task phases."""
    tool_name = str(name or "")
    args = arguments or {}
    if tool_name == "request_capability":
        return "discover"
    if tool_name in {"list_files", "read_file", "search_text", "git_status", "git_diff"}:
        return "understand"
    if tool_name in {"write_file", "edit_file"}:
        return "implement"
    if tool_name == "run_command":
        command = str(args.get("command") or "").casefold()
        if re.search(r"\bpip(?:3(?:\.\d+)?)?\s+install\b|\bpython(?:3)?\s+-m\s+pip\s+install\b", command):
            return "setup"
        if re.search(r"\b(pytest|unittest|npm\s+test|pnpm\s+test|yarn\s+test|cargo\s+test|ruff|mypy|basedpyright)\b", command):
            return "test"
        if re.search(r"\b(build|compile|check|lint|typecheck)\b", command):
            return "test"
        return "implement"
    if tool_name in {"start_process", "process_status", "process_output", "wait_for_process"}:
        return "preview"
    if tool_name in {"browser_inspect"}:
        return "verify"
    if tool_name == "show_plan_ui":
        return "plan"
    if tool_name == "ask_user":
        return "waiting"
    if tool_name == "delegate_to_subagent":
        return "plan"
    return None


def is_stale_task_phase(current_phase: str | None, incoming_phase: str | None) -> bool:
    """Reject delayed early-phase callbacks after a task has materially progressed.

    Setup/implementation/test/preview/verification can legitimately loop between
    each other (for example, fix after a failed test). Only stale understand and
    discover callbacks are suppressed; they must never rewind a later phase.
    """
    current = str(current_phase or "").casefold()
    incoming = str(incoming_phase or "").casefold()
    protected = {
        "plan", "setup", "implement", "test", "preview", "verify",
        "waiting", "finish", "blocked",
    }
    return current in protected and incoming in {"understand", "discover"}


def format_task_phase(phase: str | None) -> str:
    """Return a readable phase label with a safe fallback."""
    key = str(phase or "").casefold()
    return TASK_PHASE_LABELS.get(key, str(phase or "READY").upper()[:16])


def format_capability_status(
    *,
    base_tools: list[str] | tuple[str, ...],
    active_tools: list[str] | tuple[str, ...],
    active_capabilities: list[str] | tuple[str, ...],
    blocked: dict[str, str] | None = None,
    max_tools: int = 12,
) -> str:
    """Render the currently permitted model-visible tools and compact capability state."""
    base = list(dict.fromkeys(str(item) for item in base_tools))
    base_set = set(base)
    active = [str(item) for item in active_tools if str(item) not in base_set]
    allowed = list(dict.fromkeys([*base, *active]))
    groups = list(dict.fromkeys(str(item) for item in active_capabilities))
    reasons = blocked or {}
    capability_summary = "loaded: " + (", ".join(groups) or "base only")
    if reasons:
        capability_summary += " · blocked: " + ", ".join(
            f"{name} ({str(reason)[:44]})" for name, reason in list(reasons.items())[:2]
        )
    shown = allowed[:max_tools]
    allowed_text = ", ".join(shown) or "none"
    if len(allowed) > max_tools:
        allowed_text += f", +{len(allowed) - max_tools} more"
    return "\n".join([
        "ALLOWED NOW  " + allowed_text,
        "CAPABILITIES  " + capability_summary,
    ])
