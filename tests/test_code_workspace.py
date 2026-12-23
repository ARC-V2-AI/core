from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from arc.code.launcher import (
    CodeStartupError,
    _wait_for_http_endpoints,
    missing_required_services,
)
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


def test_resolve_workspace_path_maps_bubblewrap_guest_paths_to_host_workspace(tmp_path: Path) -> None:
    target = resolve_workspace_path(tmp_path, "/workspace/phone-promo/index.html")
    assert target == (tmp_path / "phone-promo/index.html").resolve()


def test_resolve_workspace_path_accepts_absolute_path_inside_workspace(tmp_path: Path) -> None:
    host_path = tmp_path / "src" / "main.py"
    assert resolve_workspace_path(tmp_path, str(host_path)) == host_path.resolve()


def test_resolve_workspace_path_rejects_absolute_host_path_outside_workspace(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.txt"
    with pytest.raises(ValueError, match="escapes"):
        resolve_workspace_path(tmp_path, str(outside))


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


def test_generation_settings_use_request_level_reasoning_and_tool_budgets() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'id="overflow-policy"' in source
    assert 'id="reasoning-effort"' in source
    assert 'id="max-tool-call"' in source
    assert all(
        f'"{level}"' in source for level in ("auto", "none", "low", "medium", "high")
    )
    assert 'id="shell-state"' in source
    assert 'id="execution-mode"' in source
    assert 'id="approval-mode"' in source
    assert '"max_tool_call_tokens": settings["max_tool_call_tokens"]' in source
    assert '"reasoning_effort": settings["reasoning_effort"]' in source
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
    assert 'title="Model reasoning"' in source
    assert "Waiting for model" in source
    assert "Verifying result" in source
    assert "agent_started" in source
    assert "runtime_request_submitted" in source
    assert "agent_completed" in source
    assert "_activity_follow_latest" in source
    assert "table.move_cursor(row=selected_row, column=0, scroll=True)" in source
    assert "terminal_states" in source
    assert (
        'if existing_state in terminal_states and incoming_state == "RUNNING":'
        in source
    )


def test_auto_mode_uses_sandbox_and_skips_routine_subagent_approval() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'approval_mode = "none" if execution_mode == "work"' in source
    command_body = source.split("def run_command", 1)[1].split("def start_process", 1)[0]
    auto_branch = command_body.split('if execution_mode == "work":', 1)[1].split("approved = False", 1)[0]
    assert "self._review_with_subagent(" not in auto_branch
    assert "The OS sandbox is the enforcement boundary" in source
    assert "self._get_workspace_sandbox()" in source


def test_activity_payloads_are_serialized_and_truncated_before_storage() -> None:
    from arc.code.app import MAX_EVENT_DETAIL_CHARS, _bounded_activity_value

    assert '"path": "src/main.py"' in _bounded_activity_value({"path": "src/main.py"})

    payload = _bounded_activity_value("x" * (MAX_EVENT_DETAIL_CHARS + 1_000))

    assert payload is not None
    assert payload.endswith("[truncated]")
    assert len(payload) == MAX_EVENT_DETAIL_CHARS + len("\n… [truncated]")
    assert _bounded_activity_value(None) is None


def test_context_compaction_lifecycle_events_are_visible_in_activity_feed() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert '"context_compaction_started"' in source
    assert '"context_compaction_completed"' in source
    assert '"context_compaction_failed"' in source
    assert "Context ready" in source
    assert "Preparing context" in source


def test_tool_calls_render_as_non_collapsible_inline_rows_inside_chat() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'id="chat-scroll"' in source
    assert 'id="tool-calls-panel"' in source
    assert 'id="tool-call-feed"' in source
    assert "def _upsert_tool_call" in source
    assert 'card = Vertical(header, body, classes="tool-call-card")' in source
    assert 'id="current-event"' in source
    assert 'current_event.update(' in source
    assert "Collapsible(" not in source.split("def _upsert_tool_call", 1)[1].split("def _clear_tool_call_cards", 1)[0]
    assert "TOOL REQUESTED" not in source
    assert 'f"{agent_name} · TOOL {state}' not in source
    callback = source.split("def _trace_callback", 1)[1].split("def _upsert_tool_call", 1)[0]
    assert 'event_type == "tool_call_started"' not in callback
    assert 'event_type == "tool_call_completed"' not in callback


def test_clear_tool_call_cards_reuses_placeholder_without_remounting_it() -> None:
    from arc.code.app import CodingAgentApp

    class FakeWidget:
        def __init__(self, widget_id: str | None = None) -> None:
            self.id = widget_id
            self.display = True
            self.removed = False

        def remove(self) -> None:
            self.removed = True

        def update(self, _value: str) -> None:
            pass

    class FakeFeed:
        def __init__(self) -> None:
            self.placeholder = FakeWidget("tool-call-empty")
            self.card = FakeWidget()
            self.children = [self.placeholder, self.card]

        def query_one(self, selector: str, _widget_type: type) -> FakeWidget:
            assert selector == "#tool-call-empty"
            return self.placeholder

    class FakeApp:
        def __init__(self) -> None:
            self.feed = FakeFeed()
            self.tool_call_count = FakeWidget("tool-call-count")
            self._tool_call_widgets = {"call-1": object()}
            self._tool_call_order = ["call-1"]
            self._tool_call_started_at = {"call-1": 1.0}
            self._announced_tool_calls = {"call-1"}
            self._active_tool_call_id = "call-1"

        def query_one(self, selector: str, _widget_type: type) -> FakeWidget | FakeFeed:
            if selector == "#tool-call-count":
                return self.tool_call_count
            assert selector == "#tool-call-feed"
            return self.feed

    app = FakeApp()
    CodingAgentApp._clear_tool_call_cards(app)
    assert app.feed.placeholder.display is True
    assert app.feed.placeholder.removed is False
    assert app.feed.card.removed is True
    assert app._tool_call_widgets == {}
    assert app._tool_call_order == []
    assert app._tool_call_started_at == {}
    assert app._announced_tool_calls == set()
    assert app._active_tool_call_id is None

    # Repeated clears must reuse the same placeholder rather than remounting
    # a duplicate ID.
    app.feed.children = [app.feed.placeholder]
    CodingAgentApp._clear_tool_call_cards(app)
    assert app.feed.children == [app.feed.placeholder]


def test_subagent_uses_sdk_handoff_and_reports_parent_restore_state() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "self.main_agent.run_subagent(" in source
    assert "runtime_handoff" in source
    assert "snapshot_bytes" in source
    assert "parent_resume" in source
    assert "reconstructed" in source
    assert "def _handle_subagent_sdk_event" in source
    assert 'id="subagent-context-panel"' in source


def test_new_session_saves_old_session_and_recreates_runtime_context() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    clear_start = source.index('if command in {"/clear", "/new"}:')
    assert "self._start_new_session()" in source[clear_start:clear_start + 140]
    new_start = source.index("def _start_new_session")
    new_block = source[new_start:source.index("def _handle_command", new_start)]
    assert "self.main_agent.save(" in new_block
    assert "self.main_agent.reset()" in new_block
    assert "self.main_agent.initialize()" in new_block
    assert "self.main_agent.create_runtime_context()" in new_block
    assert "uuid.uuid4()" in new_block


def test_activity_marker_shows_real_elapsed_tool_time_without_spinner() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "def _tick_activity_marker" in source
    assert "time.monotonic() - started" in source
    assert "still running" in source



def test_core_exposes_native_and_programmatic_tool_modes_and_multimodal_attachment() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'id="tool-strategy"' in source
    assert '("Programmatic", "programmatic")' in source
    assert "self.main_agent.run_python(" in source
    assert 'id="attachment-path"' in source
    assert "self.client.files.read(" in source
    assert "browser_screenshot" in source
    assert "localhost/127.0.0.1/::1" in source


def test_core_asks_before_resuming_previous_session_and_supports_new_session() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "SessionChoiceScreen" in source
    assert "Resume" in source
    assert "New session" in source
    assert "def _start_new_session" in source


def test_workspace_and_browser_defaults_are_local_and_network_is_opt_in() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'value=False, id="share-network"' in source
    assert 'factory(self.workspace, share_network=True)' in source
    assert "parsed.hostname not in {\"localhost\", \"127.0.0.1\", \"::1\"}" in source



def test_write_and_edit_syntax_validation_is_deterministic(tmp_path: Path) -> None:
    from arc.code.app import _validate_workspace_text

    assert _validate_workspace_text(tmp_path / "main.py", "print('ok')\n")["valid"]
    assert not _validate_workspace_text(tmp_path / "main.py", "def broken(:\n")["valid"]
    assert _validate_workspace_text(tmp_path / "settings.json", '{"ok": true}')["valid"]
    assert not _validate_workspace_text(tmp_path / "settings.json", '{"ok": }')["valid"]
    assert _validate_workspace_text(tmp_path / "pyproject.toml", '[project]\nname = "demo"')["valid"]
    assert not _validate_workspace_text(tmp_path / "pyproject.toml", '[project\n')["valid"]



def test_attachment_picker_accepts_dropped_paths_and_external_files(tmp_path: Path) -> None:
    from arc.code.app import CodingAgentApp

    workspace = tmp_path / "workspace"
    external = tmp_path / "Downloads" / "notes with spaces.txt"
    workspace.mkdir()
    external.parent.mkdir()
    external.write_text("attachment", encoding="utf-8")
    relative_file = workspace / "notes.txt"
    relative_file.write_text("workspace attachment", encoding="utf-8")
    app = SimpleNamespace(workspace=workspace)

    assert CodingAgentApp._resolve_attachment_path(app, str(external)) == external.resolve()
    file_uri = external.as_uri()
    assert CodingAgentApp._resolve_attachment_path(app, file_uri) == external.resolve()
    assert CodingAgentApp._resolve_attachment_path(app, "notes.txt") == relative_file.resolve()


def test_attachment_dialog_supports_path_drop_and_native_picker() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "class AttachmentScreen" in source
    assert "Desktop drag-and-drop depends on terminal paste support" in source
    assert '"zenity"' in source
    assert '"kdialog"' in source
    assert "org.freedesktop.portal.FileChooser.OpenFile" in source
    assert "xdg-desktop-portal" in source
    assert "PySide6" not in source
    assert "tkinter" not in source
    assert "AttachmentListScreen" in source
    assert "self.push_screen(AttachmentScreen()" in source
    assert "def _resolve_attachment_path" in source
    assert '@work(thread=True, exclusive=True, group="attachment-picker")' in source
    assert "self.app.call_from_thread(self._finish_browse_file, selected, detail)" in source
    assert "Processing · queued" in source
    assert "PROCESSING · {processing} file(s) · extraction running" in source


def test_voice_stop_uses_stt_endpoint_and_inserts_editable_prompt_text() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    voice = source.split("def _stop_voice_recording_worker", 1)[1].split(
        "def _insert_transcribed_text", 1
    )[0]
    assert "self.client.audio.transcribe(" in voice
    assert "language=language" in voice
    assert "architecture=self._voice_architecture" in voice
    assert "_attach_file_worker" not in voice
    assert "self._insert_transcribed_text, transcript" in voice
    insert = source.split("def _insert_transcribed_text", 1)[1].split(
        "def _reset_voice_record_button", 1
    )[0]
    assert 'prompt.text = f"{existing}\\n{transcript}" if existing else transcript' in insert
    assert "prompt.focus()" in insert


def test_assistant_final_answers_render_markdown_and_code_blocks() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    end_turn = source.split("def _end_turn", 1)[1].split("def ", 1)[0]
    assert "from rich.markdown import Markdown" in end_turn
    assert "log.write(Markdown(result" in end_turn


def test_auto_sandbox_is_preflighted_and_reports_configuration() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "sandbox.status()" in source
    assert "Sandbox ready" in source or "Sandbox unavailable" in source



def test_settings_drawer_uses_supported_textual_overlay_layout():
    source = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    text = source.read_text(encoding="utf-8")
    app_start = text.index("class CodingAgentApp")
    css_start = text.index('CSS = """', app_start)
    css = text[css_start:].split('"""', 2)[1]
    assert "layers: default overlay" in css
    assert "position: absolute" in css
    assert "offset: 0 0" in css
    assert "align: center middle" in css
    assert "background: #0b1020 78%" in css
    assert "#settings-overlay-host" in css
    assert 'id="settings-close"' in text
    assert 'Button("Close  ×", id="settings-close")' in text
    assert 'Binding("escape", "close_settings"' in text
    assert "def action_close_settings(self)" in text
    declarations = [line.strip() for line in css.splitlines()]
    assert not any(line.startswith("top:") for line in declarations)
    assert not any(line.startswith("right:") for line in declarations)



def test_context_indicator_is_visible_and_updates_from_governor_events():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert 'id="context-indicator"' in source
    assert 'id="compact-now"' in source
    assert 'def _start_manual_compaction(self)' in source
    assert 'self.main_agent.request_compaction()' in source
    assert 'self.main_agent.compact_now()' in source
    assert '"context_usage_updated"' in source
    assert 'def _update_context_indicator(self, data: dict[str, Any])' in source
    assert "compaction_approaching" in source
    assert 'indicator.add_class("context-critical")' in source


def test_new_session_clears_visible_context_and_usage_state():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    start = source.index("    def _start_new_session")
    end = source.index("    def _handle_command", start)
    block = source[start:end]
    assert "self.main_agent.reset()" in block
    assert "self._usage_totals = " in block
    assert "self._last_context.clear()" in block
    assert 'self.query_one("#context-indicator", Static).update("CTX —")' in block
    assert "current_context.release()" not in block



def test_context_indicator_uses_prompt_budget_after_output_and_safety_reservations():
    from arc.code.app import _context_utilization_percentage

    data = {
        "prompt_tokens": 11_135,
        "context_window": 16_384,
        "max_output_tokens": 4_865,
        "safety_margin_tokens": 128,
    }
    assert _context_utilization_percentage(data) == 98
    assert _context_utilization_percentage({**data, "utilization": 0.72}) == 72



def test_arc_code_exposes_file_paste_preview_and_browser_inspection():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "def on_paste(self, event: Paste)" in source
    assert "Included in model prompt" in source
    assert "Opened by read_file tool" in source
    assert 'id="attachment-preview"' in source
    assert "def browser_inspect(" in source
    assert '"console_errors"' in source
    assert '"page_errors"' in source
    assert '"failed_requests"' in source


def test_arc_code_context_indicator_is_unambiguous_and_summarize_button_is_visible():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'yield Button("Summarize", id="compact-now")' in source
    assert 'label = f"CTX {self._fmt_int(prompt)} / {self._fmt_int(window)} · {percentage}%"' in source
    assert 'label = f"CTX {percentage}% · {self._fmt_int(remaining)} free"' not in source
    assert "#stream-panel { height: 2; min-height: 2; max-height: 2;" in source
    assert 'yield Static("CTX —", id="context-indicator")' in source
    composer_footer = source.split('with Horizontal(id="buttons"):', 1)[1].split('with Vertical(id="side-pane"):', 1)[0]
    assert 'id="context-indicator"' in composer_footer
    assert 'id="current-event"' in source
    assert 'yield Static("EVENT · waiting for activity", id="current-event"' in source
    assert 'id="tool-call-heading"' in source
    assert 'card = Vertical(header, body, classes="tool-call-card")' in source


def test_arc_code_uses_harness_task_hud_without_tool_count_progress():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'id="task-hud"' in source
    assert "def _update_task_hud(" in source
    assert "task_checkpoint_updated" in source
    assert "Progress update ·" not in source
    assert "_maybe_progress_update" not in source
    assert 'getattr(self.main_agent, "task_state", {})' in source


def test_arc_code_starts_with_minimal_context_and_stages_capabilities():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    start = source.index("    def _create_main_agent")
    end = source.index("    def _browser_support", start)
    block = source[start:end]
    assert 'memory=False' in block
    assert 'enable_notes=False' in block
    assert 'agent.set_available_tools(self._base_tool_names)' in block
    assert '"execute": [' in block
    assert '"inspect": [' in block
    assert '"ask_user": ["ask_user"]' in block
    assert '"memory": ["project_memory"]' in block
    assert 'def project_memory(' in source
    assert 'memory=False' in block
    assert 'def request_capability(' in source
    assert 'Browser inspection requires the Network toggle' in source
    assert 'def _reset_tool_capabilities(' in source
    assert 'registry = getattr(agent, "available_tools", agent.tools)' in source


def test_arc_code_resume_rebuilds_runtime_context_from_compact_checkpoint():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    start = source.index("    def _complete_session_choice")
    end = source.index("    def on_unmount", start)
    block = source[start:end]
    assert "self.main_agent.compact(" in block
    assert "keep_recent_turns=2" in block
    assert 'summary_source": "deterministic_harness_checkpoint"' in block
    assert "create_runtime_context()" in block


def test_arc_code_browser_tools_share_preflight_and_inspection():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert "def _browser_support(" in source
    assert 'shutil.which("chromium")' in source
    assert "playwright.chromium.launch(**options)" in source
    assert "for label, executable in candidates:" in source
    assert 'candidates.append(("playwright", str(managed_browser)))' in source
    assert "No host Chromium backend could launch." in source
    assert "self._browser_executable = executable" in source
    assert "The browser runs on the host while the development server runs in an isolated sandbox" in source
    assert '"inspect": ["browser_inspect"]' in source
    assert "def browser_screenshot(" not in source
    assert "Install Playwright" in source
    assert "Do not try to install browser packages in the sandbox" in source


def test_arc_code_renders_bounded_typed_user_questions():
    from arc.code.app import _normalize_user_question_spec

    spec = _normalize_user_question_spec({
        "title": "Choose a preview target",
        "fields": [
            {
                "id": "devices",
                "type": "multi_select",
                "label": "Devices",
                "options": ["Desktop", "Mobile"],
                "default": ["Mobile"],
            },
            {"id": "confirm", "type": "confirm", "label": "Proceed?"},
            {"id": "port", "type": "number", "label": "Port", "default": 3000},
        ],
    })
    assert spec["title"] == "Choose a preview target"
    assert [field["type"] for field in spec["fields"]] == [
        "multi_select", "confirm", "number"
    ]
    assert spec["fields"][0]["default"] == ["Mobile"]

    with pytest.raises(ValueError, match="between one and six fields"):
        _normalize_user_question_spec({
            "fields": [{"id": f"field-{i}", "type": "text"} for i in range(7)]
        })
    with pytest.raises(ValueError, match="Unsupported question field type"):
        _normalize_user_question_spec({
            "fields": [{"id": "x", "type": "html"}]
        })


def test_context_details_panel_uses_runtime_metrics_only():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'id="context-details-panel"' in source
    assert 'id="context-details-value"' in source
    assert "def _update_context_details(" in source
    assert '"Fit  "' in source
    assert "Per-component breakdown  not reported by this Runtime version" not in source


def test_context_indicator_uses_textual_compatible_static_constructor():
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    assert 'yield Static("CTX —", id="context-indicator")' in source


def test_capability_catalog_is_visible_and_website_tasks_preload_execute_and_inspect():
    from arc.code.capabilities import infer_initial_capabilities, format_capability_catalog

    selected = infer_initial_capabilities(
        "Build a responsive website and visually inspect the browser preview",
        execution_mode="work", tool_strategy="native",
        allow_shell=True, share_network=True,
    )
    assert "execute" in selected
    assert "inspect" in selected

    prompt = format_capability_catalog(
        execution_mode="work", tool_strategy="native",
        allow_shell=True, share_network=True,
        preloaded=selected,
    )
    for family in ("execute", "inspect", "git", "ask_user", "delegate", "research", "memory", "plan_ui"):
        assert f"- {family} [" in prompt
    assert "start_process" in prompt
    assert "wait_for_process" in prompt
    assert "browser_inspect" in prompt
    assert "Do not wait for the user to explicitly say" not in prompt


def test_capability_preflight_selects_research_and_git_and_respects_plan_mode():
    from arc.code.capabilities import infer_initial_capabilities

    research = infer_initial_capabilities(
        "Research the latest prices and compare current alternatives with sources",
        execution_mode="build", tool_strategy="native",
        allow_shell=True, share_network=True,
    )
    assert "research" in research

    git = infer_initial_capabilities(
        "Review the Git repository changes and prepare a commit",
        execution_mode="build", tool_strategy="native",
        allow_shell=True, share_network=False,
    )
    assert "git" in git

    plan = infer_initial_capabilities(
        "Create a roadmap and architecture trade-off comparison",
        execution_mode="plan", tool_strategy="native",
        allow_shell=True, share_network=False,
    )
    assert "plan_ui" in plan
    assert "execute" not in plan

    assert infer_initial_capabilities(
        "Build and test a website", execution_mode="work",
        tool_strategy="programmatic", allow_shell=True, share_network=True,
    ) == []


def test_capability_catalog_reports_disabled_prerequisites_instead_of_advertising_tools():
    from arc.code.capabilities import format_capability_catalog

    prompt = format_capability_catalog(
        execution_mode="work", tool_strategy="native",
        allow_shell=False, share_network=False,
    )
    assert "execute [UNAVAILABLE: Shell is disabled" in prompt
    assert "inspect [UNAVAILABLE: enable the Network toggle" in prompt
    assert "research [UNAVAILABLE: enable the Network toggle" in prompt
    assert "plan_ui [PLAN MODE ONLY]" in prompt


def test_server_process_tools_are_idempotent_and_expose_readiness_guards():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert "def _process_dedupe_key" in source
    assert "_managed_processes.get(key)" in source
    assert '"already_running": True' in source
    assert '"port_in_use": True' in source
    assert "def wait_for_process(" in source
    assert "readiness_confirmed" in source
    assert "Do not start a duplicate server" in source


def test_long_running_servers_are_not_started_with_blocking_run_command():
    from arc.code.app import _looks_like_long_running_server

    assert _looks_like_long_running_server("python3 -m http.server 8080")
    assert _looks_like_long_running_server("npm run dev -- --host 0.0.0.0")
    assert _looks_like_long_running_server("uvicorn app:app --reload --port 8000")
    assert not _looks_like_long_running_server("npm run build")
    assert not _looks_like_long_running_server("pytest -q")


def test_streamed_text_does_not_overwrite_an_active_tool_status():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    start = source.index("    def _append_live")
    end = source.index("    def _end_turn", start)
    block = source[start:end]
    assert "if not accumulated or self._active_tool_call_id:" in block
    assert '"Writing response"' not in block
    assert '"Generating response"' in block


def test_ask_user_accepts_select_alias_and_name_as_field_identifier():
    from arc.code.app import _normalize_user_question_spec

    spec = _normalize_user_question_spec({
        "fields": [{
            "name": "layout",
            "type": "select",
            "label": "Layout",
            "options": ["Centered", "Left aligned"],
        }]
    })
    assert spec["fields"][0]["id"] == "layout"
    assert spec["fields"][0]["type"] == "single_select"
    assert [option["value"] for option in spec["fields"][0]["options"]] == [
        "Centered", "Left aligned"
    ]


def test_plan_ui_is_bounded_and_supports_tables_charts_and_checklists():
    from arc.code.ui_protocol import normalize_plan_ui_spec

    normalized = normalize_plan_ui_spec({
        "title": "Project options",
        "blocks": [
            {"type": "table", "title": "Options", "columns": ["Option", "Risk"], "rows": [["A", "Low"]]},
            {"type": "bar_chart", "title": "Effort", "items": [{"label": "A", "value": 4}]},
            {"type": "checklist", "items": ["Inspect", {"label": "Test", "checked": True}]},
            {"type": "diagram", "content": "A --> B"},
        ],
    })
    assert [block["type"] for block in normalized["blocks"]] == [
        "table", "bar_chart", "checklist", "diagram"
    ]
    assert normalized["blocks"][2]["items"][1]["checked"] is True

    with pytest.raises(ValueError, match="Unsupported Plan UI block type"):
        normalize_plan_ui_spec({"blocks": [{"type": "html", "content": "<script/>"}]})
    with pytest.raises(ValueError, match="table row"):
        normalize_plan_ui_spec({
            "blocks": [{"type": "table", "columns": ["A", "B"], "rows": [["only one"]]}]
        })


def test_file_paste_extraction_supports_local_uri_and_absolute_paths(tmp_path: Path):
    from arc.code.app import _extract_file_paths_from_paste

    first = tmp_path / "notes with spaces.txt"
    second = tmp_path / "other.txt"
    first.write_text("a", encoding="utf-8")
    second.write_text("b", encoding="utf-8")
    pasted = f"{first.as_uri()}\n{second}\nhttps://example.com/not-a-file"
    result = _extract_file_paths_from_paste(pasted)
    assert result == [str(first.resolve()), str(second.resolve())]


def test_arc_code_preloads_capabilities_before_context_preflight_and_hides_context_inspector():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    worker = source.split("def _run_prompt_worker", 1)[1].split("def _attach_file_worker", 1)[0]
    assert "begin_task(prompt)" in worker
    assert "self._preflight_capabilities(prompt, settings)" in worker
    assert "self._capability_map_prompt(settings, preloaded, unavailable)" in worker
    assert "task_prompt = (" in worker
    assert "capability_map" in worker
    assert "selected_skills = select_skills(prompt, limit=2)" in worker
    assert 'self._inspect_context("MAIN", self.main_agent, task_prompt, settings)' in worker
    assert "#context-details-panel { display: none;" not in source
    assert 'yield Button("Context", id="context-details-toggle")' in source
    assert '"Fit  "' in source
    assert "#context-details-toggle, #context-details-panel { display: none; }" not in source



def test_attachment_list_remove_action_reaches_the_management_callback_and_footer_is_aligned():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    modal = source.split("class AttachmentListScreen", 1)[1].split("class AttachmentScreen", 1)[0]
    assert 'self.dismiss(f"remove:{event.button.id.removeprefix(' in modal
    assert "#attachment-list-actions { height: 3; min-height: 3;" in modal
    assert "#attachment-list-actions Button" in modal


def test_attachment_picker_runs_outside_the_ui_thread_and_can_be_closed():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    picker = source.split("class AttachmentScreen", 1)[1].split("class CodingAgentApp", 1)[0]
    browse_handler = picker.split("def on_button_pressed", 1)[1].split("def _browse_file", 1)[0]
    assert 'self._browse_file()' in browse_handler
    browse_method = picker.split("def _browse_file(self)", 1)[1].split("@work", 1)[0]
    assert "self._browse_file_worker()" in browse_method
    assert "subprocess.run(" not in browse_method
    assert "You can still cancel this dialog." in picker
    assert "if not self.is_mounted:" in picker


def test_attachment_processing_placeholder_is_visible_before_file_read_starts():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    selected = source.split("def _on_attachment_selected", 1)[1].split("def _on_attachment_management_action", 1)[0]
    assert '"state": "Processing · queued"' in selected
    assert "self._refresh_attachment_preview()" in selected
    worker = source.split("def _attach_file_worker", 1)[1].split("def _toggle_voice_recording", 1)[0]
    assert '"state": "Processing · extracting text"' in worker
    assert '"state": "Ready · waiting to send"' in worker
    assert 'f"Failed · {type(exc).__name__}"' in worker


def test_stream_status_does_not_read_nonexistent_static_renderable_property():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    block = source.split("def _append_live", 1)[1].split("def _end_turn", 1)[0]
    assert ".renderable" not in block
    assert "current = self._stream_kind" in block
    assert "self._stream_kind = str(kind)" in source


def test_topbar_controls_have_readable_height_and_compact_responsive_layout():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert "#topbar { height: 4; min-height: 4;" in source
    assert "#topbar Select { height: 3; min-height: 3;" in source
    assert "#topbar SelectCurrent > Static#label" not in source
    assert "#topbar SelectCurrent Static#label { color: #dce5f2;" in source
    assert "#topbar Button {" in source
    assert 'HORIZONTAL_BREAKPOINTS = [(0, "-normal"), (100, "-wide"), (140, "-very-wide")]' in source
    assert "Screen.-wide #project-label" in source
    assert "Screen.-normal #settings-button" in source
    assert "Screen.-normal #thinking-control" in source
    assert "Screen.-normal #reasoning-control" in source
    assert "@media (max-width:" not in source
    assert "#allow-shell, #share-network { width: 7; min-width: 7; height: 3; min-height: 3;" in source



def test_task_phase_mapping_and_capability_status_are_compact_and_deterministic():
    from arc.code.task_progress import format_capability_status, format_task_phase, phase_for_tool

    assert phase_for_tool("run_command", {"command": "pip install requests"}) == "setup"
    assert phase_for_tool("run_command", {"command": "pytest -q"}) == "test"
    assert phase_for_tool("browser_inspect", {}) == "verify"
    assert format_task_phase("implement") == "IMPLEMENT"
    status = format_capability_status(
        base_tools=["read_file", "edit_file"],
        active_tools=["read_file", "edit_file", "run_command", "browser_inspect"],
        active_capabilities=["execute", "inspect"],
        blocked={"research": "network disabled"},
    )
    assert "ALLOWED NOW" in status
    assert "read_file" in status and "browser_inspect" in status
    assert "loaded: execute, inspect" in status
    assert "research (network disabled)" in status
    assert len(status.splitlines()) == 2


def test_ask_user_is_always_in_the_minimal_surface_and_auto_instructions():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    main_start = source.index('MAIN_INSTRUCTIONS = """')
    main_end = source.index('\n"""', main_start)
    instructions = source[main_start:main_end]
    worker = source.split("def _run_prompt_worker", 1)[1].split("def _attach_file_worker", 1)[0]
    assert '"request_capability", "ask_user"' in source
    assert "ask_user is always available, including Auto mode" in instructions
    assert "never loop on unavailable capabilities or failed dependency installs" in instructions
    assert "begin_task(prompt)" in worker


def test_sandbox_package_controls_are_explicit_and_confirmation_protected():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert 'id="sandbox-clear-cache"' in source
    assert 'id="sandbox-reset-packages"' in source
    assert "clear_package_cache()" in source
    assert "clear_package_environment()" in source
    assert 'self.push_screen(\n                ApprovalScreen(' in source
    assert "Wait until the current task finishes before resetting Python packages." in source


def test_core_marks_task_finished_only_after_a_nonempty_successful_result():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    end = source.split("def _end_turn", 1)[1].split("def _set_agent_state", 1)[0]
    assert 'active["status"] = "completed"' in end
    assert 'active["phase"] = "finish"' in end
    assert 'elif cancelled:' in end
    assert 'active["status"] = "paused"' in end
    assert 'active["status"] = "blocked"' in end



def test_full_tool_access_panel_is_removed_and_compact_capability_status_remains():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert "Full tool access" not in source
    assert "tool-access-panel" not in source
    assert "tool-access-details" not in source
    assert 'id="task-capability-status"' in source
    assert 'self.query_one("#task-capability-status", Static).update(rendered)' in source



def test_runtime_configuration_uses_shared_typed_constants():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert "from arc_v2_util.constants import Constant" in source
    assert 'ARC_RUNTIME_URL = Constant(default="http://127.0.0.1:7842")' in source
    assert "ARC_RUNTIME_N_CTX = Constant(default=16_384, type=int)" in source
    assert 'os.getenv("XDG_CURRENT_DESKTOP", "")' in source
    assert 'os.getenv("ARC_RUNTIME_URL"' not in source
    assert 'os.getenv("ARC_RUNTIME_N_CTX"' not in source


def test_arc_code_topbar_exposes_modes_thinking_and_reasoning_visibility() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    topbar = source.split('with Horizontal(id="topbar"):', 1)[1].split('with Vertical(id="chat-scroll"):', 1)[0]
    assert '("Normal", "build")' in topbar
    assert '("Autonomous", "work")' in topbar
    assert '("Plan", "plan")' in topbar
    assert '("Off", "none")' in topbar
    assert '("Medium", "medium")' in topbar
    assert 'id="thinking-control"' in topbar
    assert 'id="reasoning-effort-label"' in topbar
    assert 'id="reasoning-effort"' in topbar
    assert 'id="reasoning-control"' in topbar
    assert 'Static("Show model reasoning", id="reasoning-label")' in topbar
    assert 'id="show-reasoning"' in topbar
    assert 'id="settings-button"' in topbar
    assert 'id="tool-strategy"' not in topbar
    assert 'id="allow-shell"' not in topbar
    assert 'id="share-network"' not in topbar


def test_settings_drawer_groups_execution_model_runtime_sandbox_and_voice_controls() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    drawer = source.split('with Vertical(id="settings-drawer"):', 1)[1].split('yield Footer()', 1)[0]
    for heading in (
        "EXECUTION & PERMISSIONS", "MODEL & CONTEXT", "THINKING & REASONING",
        "RUNTIME & RESOURCES", "SANDBOX PACKAGES", "VOICE",
    ):
        assert heading in drawer
    for control_id in (
        "approval-mode", "tool-strategy", "allow-shell", "share-network",
        "max-output", "context-limit", "subagent-context-limit",
        "max-tool-call", "temperature", "overflow-policy",
        "runtime-details", "memory-details", "token-status", "usage-status",
        "voice-language", "voice-architecture",
    ):
        assert f'id="{control_id}"' in drawer
    assert '#settings-drawer { width: 92;' in source


def test_execution_modes_have_explicit_user_facing_behavior_descriptions() -> None:
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert "Normal · can ask whenever a decision or permission is needed." in source
    assert "Autonomous · completes the task independently" in source
    assert "Plan · research, compare and prepare a proposal" in source



def test_subagent_panel_is_visible_inline_during_and_after_delegation() -> None:
    app_path = Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py"
    source = app_path.read_text(encoding="utf-8")
    chat = source.split('with Vertical(id="chat-scroll"):', 1)[1].split('with Vertical(id="stream-panel"):', 1)[0]
    side = source.split('with Vertical(id="side-pane"):', 1)[1].split('with Vertical(id="settings-overlay-host"):', 1)[0]
    assert 'with Vertical(id="subagent-panel"):' in chat
    assert 'with Vertical(id="subagent-panel"):' not in side
    assert 'panel.display = True' in source.split("def _set_subagent_state", 1)[1].split("def _set_subagent_task", 1)[0]
    assert "#subagent-panel { display: none;" in source
    assert 'id="subagent-preview"' in chat
    assert 'id="subagent-context-panel"' in chat



def test_terminal_ui_layout_keeps_chat_flexible_and_chrome_compact() -> None:
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    app_start = source.index("class CodingAgentApp")
    css = source[source.index('CSS = """', app_start):].split('"""', 2)[1]
    # The transcript must remain the flexible, scrollable center of the UI.
    assert "#chat-scroll { height: 1fr; overflow-y: auto; }" in css
    assert "#conversation { height: 1fr; min-height: 8;" in css
    # Fixed chrome is deliberately compact, leaving room even in small terminal heights.
    assert "#topbar { height: 4; min-height: 4;" in css
    assert "#stream-panel { height: 4; min-height: 4; max-height: 4;" in css
    assert "#stream-header { height: 3; min-height: 3;" in css
    assert "#context-details-toggle { width: 16; min-width: 15;" in css
    assert "#compact-now { width: 16; min-width: 15;" in css
    assert "#task-hud { height: 3; min-height: 3; max-height: 3;" in css
    assert "#composer { height: auto; min-height: 6; max-height: 11;" in css
    assert "#prompt { height: 4; min-height: 3;" in css
    assert "#tool-calls-panel { height: auto; min-height: 1; max-height: 5;" in css
    assert "#context-indicator { width: auto; min-width: 16; max-width: 30;" in css



def test_context_inspector_is_collapsed_by_default_and_has_readable_title():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert 'with Collapsible(title="Context inspector", id="context-details-panel", collapsed=True)' in source
    assert "#context-details-panel > CollapsibleTitle { height: 1; color: #e2e8f0;" in source
    assert 'Button("Compact", id="compact-now")' in source
    assert 'Button("Summarize", id="compact-now")' not in source


def test_toolbar_select_previews_use_short_readable_labels():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    topbar = source.split('with Horizontal(id="topbar"):', 1)[1].split('with Vertical(id="chat-scroll"):', 1)[0]
    for label in ('("Auto", "auto")', '("Off", "none")', '("Low", "low")',
                  '("Medium", "medium")', '("High", "high")'):
        assert label in topbar
    assert "Thinking · Medium" not in topbar
    assert "Thinking · High" not in topbar


def test_terminal_ui_has_unique_widget_ids_and_settings_can_shrink() -> None:
    import re
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    ids = re.findall(r'id="([^"]+)"', source[source.index("class CodingAgentApp"):])
    assert len(ids) == len(set(ids)), "duplicate Textual widget IDs make query_one/event routing ambiguous"
    app_start = source.index("class CodingAgentApp")
    css = source[source.index('CSS = """', app_start):].split('"""', 2)[1]
    assert "#settings-drawer { width: 92; min-width: 0; max-width: 94%;" in css
    assert "#settings-drawer Input, #settings-drawer Select { width: 1fr; min-width: 0;" in css
    assert "#subagent-panel { display: none; height: auto; max-height: 12; min-height: 0;" in css
    assert "#subagent-preview { height: auto; max-height: 5; min-height: 1;" in css




def test_responsive_stylesheet_uses_flat_textual_selectors_not_nested_web_css():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    app_start = source.index("class CodingAgentApp")
    css = source[source.index('CSS = """', app_start):].split('"""', 2)[1]
    assert "Screen.-wide #project-label" in css
    assert "Screen.-normal #settings-button" in css
    assert "Screen.-wide {\n        #" not in css
    assert "Screen.-normal {\n        #" not in css


def test_arc_code_stylesheet_uses_valid_textual_display_and_spacing_values() -> None:
    import asyncio

    from textual.app import App, ComposeResult
    from textual.widgets import Static

    from arc.code.app import CodingAgentApp

    class StylesheetValidationApp(App[None]):
        CSS = CodingAgentApp.CSS

        def compose(self) -> ComposeResult:
            yield Static("Validate the complete ARC Code stylesheet.")

    async def validate_stylesheet() -> None:
        app = StylesheetValidationApp()
        async with app.run_test(size=(120, 40)):
            pass

    # Textual itself must parse the real production stylesheet. This catches
    # unsupported browser-CSS values before the application reaches runtime.
    asyncio.run(validate_stylesheet())


def test_arc_code_uses_gallery_widgets_for_interactive_terminal_workflows():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    imports = source.split("from textual.widgets import (", 1)[1].split(")", 1)[0]
    for widget in ("Button", "Checkbox", "Collapsible", "DataTable", "Footer", "Header",
                   "Input", "RichLog", "Select", "Static", "Switch", "TextArea"):
        assert widget in imports
    assert 'yield RichLog(id="conversation"' in source
    assert 'yield TextArea("", id="prompt"' in source
    assert 'with Collapsible(title="Context inspector", id="context-details-panel", collapsed=True)' in source
    assert 'with Collapsible(title="Full tool access"' not in source
    assert 'yield Static("Thinking", id="reasoning-effort-label")' in source
    assert 'yield Static("Show model reasoning", id="reasoning-label")' in source


def test_capability_map_prompts_proactive_activation_of_available_families() -> None:
    from arc.code.capabilities import format_capability_catalog

    prompt = format_capability_catalog(
        execution_mode="work",
        tool_strategy="native",
        allow_shell=True,
        share_network=True,
        preloaded=["ask_user"],
    )
    assert "AVAILABLE ON REQUEST" in prompt
    assert "call request_capability proactively" in prompt
    assert "user does not need to explicitly name the tool" in prompt

    app_prompt = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert "the user does not need to name the tool or say" in app_prompt
    assert "before saying that its tools are unavailable" in app_prompt



def test_voice_transcription_waits_for_active_agent_turn_and_preserves_timeout_audio() -> None:
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    voice = source.split("def _stop_voice_recording_worker", 1)[1].split(
        "def _insert_transcribed_text", 1
    )[0]
    assert "if self._busy:" in voice
    assert "self._wait_for_agent_idle()" in voice
    assert voice.index("self._wait_for_agent_idle()") < voice.index("self.client.audio.transcribe(")
    assert "preserve_audio = True" in voice
    assert "if path is not None and not preserve_audio:" in voice
    assert "group=\"voice\"" in source
    recorder = source.split("def _toggle_voice_recording", 1)[1].split(
        "def _wait_for_agent_idle", 1
    )[0]
    assert "if self._busy" not in recorder


def test_wait_for_agent_idle_returns_after_runtime_owner_finishes_and_times_out() -> None:
    import threading
    import time as time_module
    from arc.code.app import CodingAgentApp

    app = object.__new__(CodingAgentApp)
    app._busy = True
    thread = threading.Thread(
        target=lambda: (time_module.sleep(0.03), setattr(app, "_busy", False)),
        daemon=True,
    )
    thread.start()
    app._wait_for_agent_idle(timeout=1.0)
    thread.join(timeout=1.0)
    assert app._busy is False

    app._busy = True
    try:
        app._wait_for_agent_idle(timeout=0)
    except TimeoutError as exc:
        assert "recording was preserved" in str(exc)
    else:
        raise AssertionError("Expected bounded Runtime-idle wait to time out")


def test_stale_early_task_phases_cannot_rewind_advanced_work() -> None:
    from arc.code.task_progress import is_stale_task_phase

    assert is_stale_task_phase("setup", "discover")
    assert is_stale_task_phase("implement", "understand")
    assert is_stale_task_phase("test", "discover")
    assert is_stale_task_phase("verify", "understand")
    assert is_stale_task_phase("finish", "discover")
    assert not is_stale_task_phase("starting", "discover")
    assert not is_stale_task_phase("discover", "understand")
    # Test -> implement is a valid repair loop, not a stale callback.
    assert not is_stale_task_phase("test", "implement")


def test_all_task_phase_update_paths_use_stale_phase_guard() -> None:
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "app.py").read_text(encoding="utf-8")
    assert "if is_stale_task_phase(self._current_task_phase, phase):" in source
    assert "if is_stale_task_phase(self._current_task_phase, incoming_phase):" in source
    assert "if not is_stale_task_phase(self._current_task_phase, incoming_phase):" in source

