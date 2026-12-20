from __future__ import annotations

import ast
from pathlib import Path

import pytest

from arc.code.launcher import CodeStartupError, _wait_for_http_endpoints, missing_required_services
from arc.code.workspace import (
    atomic_write_text,
    is_sensitive_path,
    resolve_workspace_path,
    unified_file_diff,
)


def test_missing_required_services_reports_only_missing() -> None:
    assert missing_required_services({"memory"}) == ["inference-runtime"]
    assert missing_required_services({"memory", "inference-runtime"}) == []


def test_resolve_workspace_path_accepts_nested_paths(tmp_path: Path) -> None:
    target = resolve_workspace_path(tmp_path, "src/arc/main.py")
    assert target == (tmp_path / "src/arc/main.py").resolve()


def test_resolve_workspace_path_rejects_traversal(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="escapes"):
        resolve_workspace_path(tmp_path, "../outside.txt")


def test_resolve_workspace_path_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    link = tmp_path / "outside-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are unavailable on this filesystem")
    with pytest.raises(ValueError, match="escapes"):
        resolve_workspace_path(tmp_path, "outside-link/file.txt")


def test_sensitive_paths_are_detected() -> None:
    assert is_sensitive_path(Path(".env"))
    assert is_sensitive_path(Path("certs/private.pem"))
    assert is_sensitive_path(Path(".ssh/id_ed25519"))
    assert not is_sensitive_path(Path(".env.example"))
    assert not is_sensitive_path(Path("src/main.py"))


def test_unified_diff_and_atomic_write(tmp_path: Path) -> None:
    target = tmp_path / "main.py"
    target.write_text("print('old')\n", encoding="utf-8")
    diff = unified_file_diff("main.py", "print('old')\n", "print('new')\n")
    assert "-print('old')" in diff
    assert "+print('new')" in diff

    atomic_write_text(target, "print('new')\n")
    assert target.read_text(encoding="utf-8") == "print('new')\n"


def test_new_file_diff_marks_creation() -> None:
    diff = unified_file_diff("created.txt", None, "created\n")
    assert "/dev/null" in diff
    assert "+created" in diff


def test_http_readiness_retries_until_both_endpoints_are_ready() -> None:
    attempts = 0
    elapsed = 0.0

    def probe() -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionError("service is still starting")

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    _wait_for_http_endpoints(
        timeout=5,
        probe=probe,
        sleep=sleep,
        monotonic=lambda: elapsed,
    )
    assert attempts == 3


def test_http_readiness_reports_timeout_and_last_error() -> None:
    elapsed = 0.0

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    def probe() -> None:
        raise ConnectionError("connection refused")

    with pytest.raises(CodeStartupError, match="connection refused"):
        _wait_for_http_endpoints(
            timeout=2,
            probe=probe,
            sleep=sleep,
            monotonic=lambda: elapsed,
        )


def test_arc_code_app_is_valid_python_source() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    ast.parse(app_path.read_text(encoding="utf-8"), filename=str(app_path))



def test_generation_settings_use_constrained_controls_and_visible_switch_rows() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'id="overflow-policy"' in source
    assert "Select(" in source
    assert "allow_blank=False" in source
    assert 'classes="setting-toggle"' in source
    assert 'id="reasoning-state"' in source
    assert 'id="shell-state"' in source
    assert 'id="execution-mode"' in source
    assert 'id="approval-mode"' in source
    assert "def on_switch_changed" in source
    assert "def on_select_changed" in source
    assert "def _update_approval_description" in source



def test_unattended_command_policy_allows_only_non_mutating_inspection() -> None:
    from arc.code.policy import unattended_command_policy

    assert unattended_command_policy("git status --short")[0]
    assert unattended_command_policy("git diff --stat")[0]
    assert unattended_command_policy("ruff check --no-cache src")[0]
    assert not unattended_command_policy("ruff check src")[0]
    assert not unattended_command_policy("python -m compileall -q src")[0]
    assert not unattended_command_policy("pytest")[0]
    assert not unattended_command_policy("rm -rf build")[0]
    assert not unattended_command_policy("python -c 'print(1)'")[0]
    assert not unattended_command_policy("git status; rm -rf .")[0]
    assert not unattended_command_policy("git status" + chr(13) + "rm -rf .")[0]
    assert not unattended_command_policy("git status" + chr(10) + "rm -rf .")[0]


def test_activity_detail_is_bounded_and_expandable() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "DataTable.RowSelected" in source
    assert "MAX_EVENT_DETAIL_CHARS" in source
    assert "tool_call_started" in source
    assert "tool_call_completed" in source
    assert "MODEL REASONING" in source
    assert "Request submitted · waiting" in source
    assert "Thinking · waiting for the first token" in source
    assert "agent_started" in source
    assert "runtime_request_submitted" in source
    assert "agent_completed" in source
    assert "_activity_follow_latest" in source
    assert "table.move_cursor(row=selected_row, column=0, scroll=True)" in source
    assert "terminal_states" in source
    assert 'if existing_state in terminal_states and incoming_state == "RUNNING":' in source


def test_unattended_work_mode_requires_subagent_review() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'if execution_mode == "work":' in source
    assert 'approval_mode = "review"' in source
    assert "def _review_with_subagent" in source
    assert "When uncertain, REJECT." in source



def test_activity_payloads_are_serialized_and_truncated_before_storage() -> None:
    from arc.code.app import _bounded_activity_value

    assert '"path": "src/main.py"' in _bounded_activity_value({"path": "src/main.py"})
    payload = _bounded_activity_value("x" * 5_000)
    assert payload is not None
    assert len(payload) < 2_500
    assert payload.endswith("[truncated]")
    assert _bounded_activity_value(None) is None



def test_context_compaction_lifecycle_events_are_visible_in_activity_feed() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert '"context_compaction_started"' in source
    assert '"context_compaction_summary_started"' in source
    assert '"context_compaction_fallback"' in source
    assert '"context_compaction_completed"' in source
    assert '"context_compaction_failed"' in source
    assert "Compressing conversation history before the next request" in source
    assert "Using a deterministic context summary · continuing" in source
