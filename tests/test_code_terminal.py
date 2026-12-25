from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from arc_v2_inference_client import AgentEvent, StreamEvent
from prompt_toolkit.keys import Keys

from arc.code.terminal.app import (
    DisplayEntry, KittyVoiceInput, SlashCommandCompleter, TerminalCodeApp, TranscriptPane,
)
from arc.code.terminal.bridge import AgentBridge, Interaction, SYSTEM_INSTRUCTIONS
from arc.code.terminal.settings import CodeSettings


def test_terminal_settings_enable_memory_and_notes_by_default():
    settings = CodeSettings.load(Path("/nonexistent/arc-code-settings.json"))
    assert settings.memory_enabled is True
    assert settings.notes_enabled is True
    assert settings.mode == "build"
    assert settings.thinking == "medium"


def test_terminal_settings_persist_and_restore_feature_toggles(tmp_path: Path):
    path = tmp_path / "settings.json"
    settings = CodeSettings(memory_enabled=False, notes_enabled=True, voice_key="c-r")
    settings.save(path)

    restored = CodeSettings.load(path)

    assert restored.memory_enabled is False
    assert restored.notes_enabled is True
    assert restored.voice_key == "c-r"


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("memory_enabled", "off", False),
        ("notes_enabled", "off", False),
        ("mouse_enabled", "off", False),
        ("mode", "auto", "auto"),
        ("thinking", "high", "high"),
        ("voice_mode", "toggle", "toggle"),
    ],
)
def test_terminal_settings_update_values(key, value, expected):
    settings = CodeSettings()
    actual = CodeSettings.update_value(settings, key, value)
    assert getattr(settings, key) == expected
    assert actual == str(expected)


def test_invalid_saved_numeric_settings_fall_back_to_defaults(tmp_path: Path):
    path = tmp_path / "settings.json"
    path.write_text('{"context_limit": "broken", "memory_enabled": true}', encoding="utf-8")
    settings = CodeSettings.load(path)
    assert settings.context_limit == 16_384
    assert settings.memory_enabled is True


def test_interaction_blocks_until_terminal_ui_resolves_it():
    interaction = Interaction("permission", "Allow shell?", "Need to run tests.", ("allow", "deny"))
    outcome: list[str] = []
    worker = threading.Thread(target=lambda: outcome.append(interaction.wait()), daemon=True)
    worker.start()

    time.sleep(0.03)
    assert worker.is_alive()
    interaction.resolve("deny")
    worker.join(timeout=1)

    assert worker.is_alive() is False
    assert outcome == ["deny"]


def test_tool_and_reasoning_entries_are_collapsed_by_default():
    tool_entry = DisplayEntry("tool", label="read_file", state="DONE")
    reasoning_entry = DisplayEntry("reasoning", content="Plan", label="Model reasoning")
    assert tool_entry.expanded is False
    assert reasoning_entry.expanded is False


def test_clicking_a_transcript_card_toggles_its_expanded_state():
    entry = DisplayEntry("tool", label="read_file")
    app = object.__new__(TerminalCodeApp)
    app._entries = [entry]
    app.application = SimpleNamespace(invalidate=lambda: None)

    app._toggle_card(entry.identifier)
    assert entry.expanded is True
    app._toggle_card(entry.identifier)
    assert entry.expanded is False


def test_clickable_transcript_fragments_use_prompt_toolkit_mouse_event_signature():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "terminal" / "app.py").read_text(encoding="utf-8")
    assert "lambda mouse_event, key=entry.identifier: self._handle_card_mouse_event(mouse_event, key)" in source
    assert "MouseEventType.MOUSE_UP" in source
    assert "lambda app, mouse_event, key=entry.identifier" not in source


def test_terminal_frontend_parses_dropped_paths_and_file_uris(tmp_path: Path):
    first = tmp_path / "first file.txt"
    second = tmp_path / "second.txt"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    app = object.__new__(TerminalCodeApp)

    paths, prompt = app._extract_dropped_paths(
        f"Please inspect these files.\n{first}\nfile://{second}\n"
    )

    assert paths == [first.resolve(), second.resolve()]
    assert prompt == "Please inspect these files."


def test_prompt_toolkit_frontend_uses_sdk_bridge_and_no_textual_imports():
    source_root = Path(__file__).parents[1] / "src" / "arc" / "code" / "terminal"
    app_source = (source_root / "app.py").read_text(encoding="utf-8")
    bridge_source = (source_root / "bridge.py").read_text(encoding="utf-8")

    assert "from prompt_toolkit.application import Application" in app_source
    assert "FormattedTextControl" in app_source
    assert "from rich.markdown import Markdown" in app_source
    assert "from arc_v2_inference_client import AgentEvent, StreamEvent" in app_source
    assert "from textual" not in app_source
    assert "self.client.agent(" in bridge_source
    assert "memory=self.settings.memory_enabled" in bridge_source
    assert "enable_notes=self.settings.notes_enabled" in bridge_source
    assert "self.client.sandbox(" in bridge_source
    assert "self.client.files.read(" in bridge_source
    assert "self.bridge.client.audio.transcribe(" in app_source
    assert "self.agent.stream(prompt, trace=True" in bridge_source


def test_agent_sdk_memory_notes_and_compaction_are_configured_in_bridge():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "terminal" / "bridge.py").read_text(encoding="utf-8")
    assert "memory=self.settings.memory_enabled" in source
    assert "enable_notes=self.settings.notes_enabled" in source
    assert "compaction_enabled=True" in source
    assert "compaction_threshold=0.72" in source
    assert "make_memory_tool(self.client.memory)" in source
    assert "make_notes_tool(self.agent.notes)" in source


def test_shell_and_network_permissions_are_explicit_and_session_scoped():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "terminal" / "bridge.py").read_text(encoding="utf-8")
    assert '("allow", "deny")' in source
    assert "Approval applies to this ARC Code session only" in source
    assert 'if permission == "shell" and self._shell_allowed' in source
    assert 'if permission == "network" and self._network_allowed' in source
    assert "Auto Review rejected this dependency" in source
    assert "Auto Review assesses the package choice" in source


def test_long_running_process_tools_use_the_sdk_bubblewrap_sandbox():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "terminal" / "bridge.py").read_text(encoding="utf-8")
    assert "self._get_sandbox().start_process(command, cwd=relative_cwd)" in source
    assert "sandbox.process_status(process_id)" in source
    assert "sandbox.process_output(process_id)" in source
    assert "self._get_sandbox().stop_process(process_id)" in source


def test_browser_preflight_installs_host_playwright_only_after_interaction():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "terminal" / "bridge.py").read_text(encoding="utf-8")
    assert "def _approve_host_browser_install" in source
    assert '("allow", "deny", "review")' in source
    assert '"playwright>=1.45"' in source
    assert '"playwright", "install", "chromium"' in source
    assert "def _browser_inspect" in source


def test_agent_bridge_interaction_callback_pauses_and_returns_user_decision():
    bridge = object.__new__(AgentBridge)
    received: list[Interaction] = []

    def request_interaction(request: Interaction) -> None:
        received.append(request)
        request.resolve("allow")

    bridge.request_interaction = request_interaction

    result = AgentBridge._interact(
        bridge,
        "permission",
        "Allow shell?",
        "Run tests in the workspace.",
        ("allow", "deny"),
    )

    assert result == "allow"
    assert len(received) == 1
    assert received[0].result == "allow"


def test_network_sandbox_is_separate_and_does_not_close_existing_local_processes(tmp_path: Path):
    created = []

    class FakeSandbox:
        def __init__(self, network: bool) -> None:
            self.network = network
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class FakeClient:
        def sandbox(self, workspace, *, share_network: bool = False):
            sandbox = FakeSandbox(share_network)
            created.append(sandbox)
            return sandbox

    bridge = object.__new__(AgentBridge)
    bridge.workspace = tmp_path
    bridge.client = FakeClient()
    bridge._network_allowed = False
    bridge._sandboxes = {}

    isolated = AgentBridge._get_sandbox(bridge)
    bridge._network_allowed = True
    networked = AgentBridge._get_sandbox(bridge)

    assert isolated is not networked
    assert isolated.network is False
    assert networked.network is True
    assert isolated.closed is False
    assert created == [isolated, networked]

    AgentBridge._recreate_sandbox(bridge)
    assert isolated.closed is True
    assert networked.closed is True


def test_kitty_voice_input_converts_ctrl_keydown_and_keyup():
    from prompt_toolkit.input.vt100_parser import Vt100Parser

    releases: list[bool] = []
    voice_input = object.__new__(KittyVoiceInput)
    voice_input._pending_input = ""
    voice_input._kitty_partial = ""
    voice_input._kitty_voice_code = 114
    voice_input._kitty_voice_modifiers = 5
    voice_input._kitty_event_pattern = __import__("re").compile(
        r"\x1b\[(?:(?P<code>\d+);(?P<mods>\d+):(?P<event>[123])u|"
        r"(?P<sequence>\d+);(?P<seqmods>\d+):(?P<seqevent>[123])(?P<final>[ABCDHF~]))"
    )
    voice_input._on_voice_release = lambda: releases.append(True)
    voice_input._buffer = []
    voice_input.stdin_reader = SimpleNamespace(
        read=lambda: "\x1b[114;5:1u\x1b[114;5:3u\x1b[1;1:1A"
    )
    voice_input.vt100_parser = Vt100Parser(
        lambda key_press: voice_input._buffer.append(key_press)
    )

    keys = voice_input.read_keys()

    assert len(keys) == 2
    assert keys[0].data == "\x12"
    assert keys[1].data == "\x1b[A"
    assert releases == [True]


def test_press_voice_setting_is_persistable_and_toggle_remains_default():
    settings = CodeSettings()
    assert settings.voice_mode == "toggle"
    assert CodeSettings.update_value(settings, "voice_mode", "press") == "press"
    assert settings.voice_mode == "press"


def test_transcript_scroll_follow_pauses_and_resumes():
    pane = object.__new__(TranscriptPane)
    pane.vertical_scroll = 60
    pane.max_scroll = 120
    pane.follow_latest = True

    pane.scroll_page_up()
    assert pane.follow_latest is False
    assert pane.vertical_scroll == 50

    pane.scroll_page_down()
    assert pane.vertical_scroll == 60
    assert pane.follow_latest is False

    pane.scroll_to_latest()
    assert pane.vertical_scroll == 120
    assert pane.follow_latest is True


def test_usage_telemetry_preserves_actual_sdk_context_window():
    app = object.__new__(TerminalCodeApp)
    app.settings = CodeSettings(context_limit=16_384)
    app._session_tokens = {"prompt": 0, "completion": 0, "total": 0}
    app._context_prompt = None
    app._context_window = 262_144
    app._context_remaining = None

    app._update_usage({"prompt_tokens": 12_000, "completion_tokens": 800})

    assert app._context_prompt == 12_000
    assert app._context_window == 262_144
    assert app._context_remaining == 250_144


def test_terminal_app_focuses_input_area_window_in_layout(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(CodeSettings, "load", lambda: CodeSettings())
    monkeypatch.setattr(
        "arc.code.terminal.app.AgentBridge",
        lambda *args, **kwargs: SimpleNamespace(),
    )

    app = TerminalCodeApp(tmp_path)

    assert app.application.layout.current_window is app.input_area.window


def test_transcript_cards_toggle_only_on_mouse_up_not_hover():
    from prompt_toolkit.mouse_events import MouseEventType

    entry = DisplayEntry("reasoning", content="Reasoning")
    app = object.__new__(TerminalCodeApp)
    app._entries = [entry]
    app.application = SimpleNamespace(invalidate=lambda: None)

    app._handle_card_mouse_event(SimpleNamespace(event_type=MouseEventType.MOUSE_MOVE), entry.identifier)
    assert entry.expanded is False

    app._handle_card_mouse_event(SimpleNamespace(event_type=MouseEventType.MOUSE_DOWN), entry.identifier)
    assert entry.expanded is False

    app._handle_card_mouse_event(SimpleNamespace(event_type=MouseEventType.MOUSE_UP), entry.identifier)
    assert entry.expanded is True


def test_slash_command_completer_suggests_commands_and_arguments():
    from prompt_toolkit.document import Document

    completer = SlashCommandCompleter()

    commands = list(completer.get_completions(Document("/mo"), None))
    assert any(item.display_text == "/mode" for item in commands)

    modes = list(completer.get_completions(Document("/mode b"), None))
    assert [(item.text, item.display_text) for item in modes] == [("uild", "build")]

    settings = list(completer.get_completions(Document("/settings mem"), None))
    assert any(item.display_text == "memory" for item in settings)

    values = list(completer.get_completions(Document("/settings memory o"), None))
    assert {item.display_text for item in values} == {"on", "off"}


def test_bridge_sdk_trace_callback_forwards_tool_events_to_terminal():
    captured = {}
    emitted = []

    class FakeClient:
        def agent(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

    bridge = object.__new__(AgentBridge)
    bridge.client = FakeClient()
    bridge.settings = CodeSettings()
    bridge._workspace_tools = lambda: []
    bridge.emit = emitted.append

    AgentBridge._create_agent(bridge)
    event = AgentEvent("tool_call_started", {"call_id": "call-1", "name": "read_file"})
    captured["event_callback"](event)

    assert emitted[0]["type"] == "agent_event"
    assert emitted[0]["event"] is event


def test_terminal_receives_sdk_tool_events_and_splits_reasoning_at_tool_boundaries():
    first_reasoning = DisplayEntry("reasoning", content="Inspect files")
    app = object.__new__(TerminalCodeApp)
    app._entries = [first_reasoning]
    app._tool_entries = {}
    app._current_text = DisplayEntry("assistant", content="Searching")
    app._current_reasoning = first_reasoning

    app._handle_bridge_event({
        "type": "agent_event",
        "event": AgentEvent(
            "tool_call_started",
            {"call_id": "call-1", "name": "list_files"},
        ),
    })

    assert app._current_reasoning is None
    tool_entry = app._tool_entries["call-1"]
    assert tool_entry.label == "list_files"
    assert tool_entry.state == "RUNNING"

    app._handle_sdk_event(
        AgentEvent(
            "tool_call_completed",
            {"call_id": "call-1", "success": True, "duration_ms": 12},
        )
    )
    assert tool_entry.state == "DONE"
    assert tool_entry.duration_ms == 12

    app._handle_sdk_event(StreamEvent("reasoning", {}, reasoning="Review results"))
    assert app._current_reasoning is not None
    assert app._current_reasoning is not first_reasoning
    assert app._current_reasoning.content == "Review results"


def test_core_tool_surface_has_ten_tools_and_execution_is_on_demand():
    source = (Path(__file__).parents[1] / "src" / "arc" / "code" / "terminal" / "bridge.py").read_text(encoding="utf-8")
    assert '"request_capability"' in source
    assert '"run_command", "start_process", "process_status", "process_output"' in source
    assert "self._activated_capabilities" in source
    assert "event_callback=self._emit_agent_event" in source
    assert "request_permission," not in source


def test_execute_capability_is_available_in_build_but_blocked_in_plan():
    bridge = object.__new__(AgentBridge)
    bridge.settings = CodeSettings(mode="build")
    bridge._capability_tools = {"execute": ["run_command", "start_process"]}
    bridge._activated_capabilities = set()
    emitted = []
    calls = []
    bridge.emit = emitted.append
    bridge._apply_feature_settings = lambda: calls.append("apply")

    result = AgentBridge._activate_capability(bridge, "execute")
    assert result == {
        "ok": True,
        "capability": "execute",
        "enabled_tools": ["run_command", "start_process"],
    }
    assert bridge._activated_capabilities == {"execute"}
    assert calls == ["apply"]

    bridge.settings.mode = "plan"
    blocked = AgentBridge._activate_capability(bridge, "execute")
    assert blocked["blocked"] is True
    assert calls == ["apply"]


def test_shell_and_network_prompts_are_triggered_by_the_tool_not_a_permission_tool(tmp_path):
    bridge = object.__new__(AgentBridge)
    bridge.workspace = tmp_path
    bridge.settings = CodeSettings(mode="build")
    bridge._shell_allowed = False
    bridge._network_allowed = False
    permission_requests = []

    def request_permission(permission, reason):
        permission_requests.append((permission, reason))
        return False

    bridge._request_permission = request_permission
    registered = AgentBridge._workspace_tools(bridge)
    names = [getattr(item, "__arc_v2_tool__").name for item in registered]
    assert "request_permission" not in names
    assert "request_capability" in names

    run_command = next(item for item in registered if getattr(item, "__arc_v2_tool__").name == "run_command")
    denied_shell = run_command("pytest -q")
    assert denied_shell["denied"] is True
    assert permission_requests[0][0] == "shell"

    bridge._shell_allowed = True
    permission_requests.clear()
    denied_network_command = run_command("python -m pip install sample-package")
    assert denied_network_command["denied"] is True
    assert permission_requests[0][0] == "network"

    permission_requests.clear()
    denied_network = AgentBridge._browser_inspect(bridge, "https://example.com")
    assert denied_network["denied"] is True
    assert permission_requests[0][0] == "network"


def test_terminal_header_is_compact_and_does_not_expose_implementation_stack():
    app = object.__new__(TerminalCodeApp)
    app.workspace = Path("/workspace/Downloads")
    app.settings = CodeSettings(mode="build")

    header = "".join(fragment[1] for fragment in app._render_header())
    assert "ARC CODE" in header
    assert "Downloads" in header
    assert "BUILD" in header
    assert "prompt_toolkit" not in header
    assert "Rich" not in header
    assert header.count("·") == 0

def test_initial_model_tool_surface_is_limited_to_ten_core_tools():
    available = []

    class FakeAgent:
        def __init__(self):
            self.tools = {}
            self.memory_enabled = False
            self.notes = SimpleNamespace(reminder_interval=0)

        def set_available_tools(self, names):
            available[:] = list(names)

    bridge = object.__new__(AgentBridge)
    bridge.settings = CodeSettings(memory_enabled=False, notes_enabled=False)
    bridge._activated_capabilities = set()
    bridge._base_tools = [
        "list_files", "read_file", "search_text", "write_file", "edit_file",
        "git_status", "git_diff", "browser_inspect", "ask_user",
        "request_capability",
    ]
    bridge._capability_tools = {
        "execute": ["run_command", "start_process"],
        "memory": ["memory"],
        "notes": ["notes"],
    }
    bridge.agent = FakeAgent()

    AgentBridge._apply_feature_settings(bridge)

    assert len(available) == 10
    assert "request_capability" in available
    assert "run_command" not in available
    assert "memory" not in available
    assert "notes" not in available

    bridge.settings.mode = "plan"
    bridge._activated_capabilities.add("execute")
    AgentBridge._apply_feature_settings(bridge)
    assert "run_command" not in available


def test_network_command_detection_covers_common_package_and_http_commands():
    needs_network = (
        "curl https://example.com",
        "git clone https://github.com/example/project.git",
        "python -m pip install requests",
        "uv sync",
        "npm install",
        "cargo add serde",
    )
    for command in needs_network:
        assert AgentBridge._command_requires_network(command), command

    assert not AgentBridge._command_requires_network("pytest -q")
    assert not AgentBridge._command_requires_network("python -m compileall src")


def test_read_file_returns_numbered_chunks_with_total_line_count_and_next_range(tmp_path: Path):
    bridge = object.__new__(AgentBridge)
    bridge.workspace = tmp_path
    target = tmp_path / "large.txt"
    target.write_text(chr(10).join(f"line {number}" for number in range(1, 301)), encoding="utf-8")

    tools = AgentBridge._workspace_tools(bridge)
    read_file = next(
        item for item in tools
        if getattr(item, "__arc_v2_tool__").name == "read_file"
    )

    first = read_file("large.txt")
    assert first["ok"] is True
    assert first["total_lines"] == 300
    assert first["start_line"] == 1
    assert first["end_line"] == 120
    assert first["next_start_line"] == 121
    assert "000001 | line 1" in first["text"]
    assert "000120 | line 120" in first["text"]

    second = read_file("large.txt", start_line=121, end_line=130)
    assert second["start_line"] == 121
    assert second["end_line"] == 130
    assert second["returned_lines"] == 10
    assert "000121 | line 121" in second["text"]
    assert "000130 | line 130" in second["text"]


def test_read_file_handles_empty_files_and_invalid_ranges(tmp_path: Path):
    bridge = object.__new__(AgentBridge)
    bridge.workspace = tmp_path
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    tools = AgentBridge._workspace_tools(bridge)
    read_file = next(
        item for item in tools
        if getattr(item, "__arc_v2_tool__").name == "read_file"
    )

    empty = read_file("empty.txt")
    assert empty["ok"] is True
    assert empty["total_lines"] == 0
    assert empty["text"] == ""

    invalid = read_file("empty.txt", start_line=4, end_line=2)
    assert invalid["error"] == "invalid_line_range"


def test_sandbox_commands_use_workspace_relative_cwd_for_run_and_start(tmp_path: Path):
    bridge = object.__new__(AgentBridge)
    bridge.workspace = tmp_path
    bridge.settings = CodeSettings(mode="build")
    bridge._shell_allowed = True
    bridge._network_allowed = True
    subdir = tmp_path / "subdir"
    subdir.mkdir()
    captured = []

    class FakeSandbox:
        def run(self, command, *, cwd, timeout_s):
            captured.append(("run", command, cwd))
            return SimpleNamespace(
                returncode=0, timed_out=False, duration_s=0.01,
                stdout="ok", stderr="",
            )

        def start_process(self, command, *, cwd):
            captured.append(("start", command, cwd))
            return SimpleNamespace(process_id="process-1", pid=1234)

    bridge._get_sandbox = lambda: FakeSandbox()
    tools = AgentBridge._workspace_tools(bridge)
    run_command = next(
        item for item in tools if getattr(item, "__arc_v2_tool__").name == "run_command"
    )
    start_process = next(
        item for item in tools if getattr(item, "__arc_v2_tool__").name == "start_process"
    )

    assert run_command("echo ready")["ok"] is True
    assert start_process("python -m http.server", cwd="subdir")["ok"] is True
    assert captured == [
        ("run", "echo ready", "."),
        ("start", "python -m http.server", "subdir"),
    ]


def test_tool_results_are_pretty_printed_as_json_and_empty_arguments_are_hidden():
    entry = DisplayEntry(
        "tool",
        label="read_file",
        state="DONE",
        arguments={},
        result='{"ok":true,"total_lines":2,"text":"000001 | hi\\n000002 | bye"}',
        expanded=True,
    )
    app = object.__new__(TerminalCodeApp)
    app._entries = [entry]
    app._current_reasoning = None
    fragments = app._render_transcript()
    rendered = "".join(fragment[1] for fragment in fragments)

    assert "ARGUMENTS" not in rendered
    assert "RESULT" in rendered
    assert '"total_lines": 2' in rendered
    assert '"ok": true' in rendered


def test_sdk_tool_result_preview_is_attached_to_the_tool_card():
    entry = DisplayEntry("tool", label="read_file", state="RUNNING")
    app = object.__new__(TerminalCodeApp)
    app._entries = [entry]
    app._tool_entries = {entry.identifier: entry}
    app._current_text = None
    app._current_reasoning = None

    app._handle_sdk_event(
        AgentEvent("tool_call_completed", {
            "call_id": entry.identifier,
            "success": True,
            "result_preview": '{"ok":true,"count":3}',
            "result_truncated": False,
        })
    )
    assert entry.result == '{"ok":true,"count":3}'
    assert entry.result_truncated is False


def test_inline_slash_preview_suggests_settings_names_and_values():
    from prompt_toolkit.document import Document

    app = object.__new__(TerminalCodeApp)
    app.input_area = SimpleNamespace(
        buffer=SimpleNamespace(document=Document("/settings memory "))
    )
    suggestions = "".join(fragment[1] for fragment in app._render_completions())
    assert "Suggestions" in suggestions
    assert "on" in suggestions
    assert "off" in suggestions
    assert "Tab to complete" in suggestions


def test_transcript_can_scroll_pagewise_and_directly_to_the_top():
    pane = object.__new__(TranscriptPane)
    pane.follow_latest = True
    pane.max_scroll = 500
    pane.viewport_height = 40
    pane.vertical_scroll = 500

    pane.scroll_page_up()
    assert pane.follow_latest is False
    assert pane.vertical_scroll == 462

    pane.scroll_to_top()
    assert pane.vertical_scroll == 0
    assert pane.follow_latest is False

    pane.scroll_to_latest()
    assert pane.vertical_scroll == 500
    assert pane.follow_latest is True



def test_transcript_scroll_controls_override_the_focused_input_editor():
    app = object.__new__(TerminalCodeApp)
    app._voice_key = "c-r"
    bindings = app._build_key_bindings()

    page_up = bindings.get_bindings_for_keys((Keys.PageUp,))
    page_down = bindings.get_bindings_for_keys((Keys.PageDown,))
    ctrl_up = bindings.get_bindings_for_keys((Keys.ControlUp,))
    ctrl_down = bindings.get_bindings_for_keys((Keys.ControlDown,))

    assert page_up and all(binding.is_global() for binding in page_up)
    assert page_down and all(binding.is_global() for binding in page_down)
    assert ctrl_up and all(binding.is_global() for binding in ctrl_up)
    assert ctrl_down and all(binding.is_global() for binding in ctrl_down)


def test_transcript_pane_scroll_by_clamps_and_disables_follow_latest():
    pane = object.__new__(TranscriptPane)
    pane.vertical_scroll = 30
    pane.max_scroll = 100
    pane.follow_latest = True

    pane.scroll_by(-12)
    assert pane.vertical_scroll == 18
    assert pane.follow_latest is False

    pane.scroll_by(500)
    assert pane.vertical_scroll == 100
    assert pane.follow_latest is True


def test_agent_instructions_encourage_notes_focused_edits_and_verification():
    assert "LONG-TASK CONTINUITY" in SYSTEM_INSTRUCTIONS
    assert "FILE-EDITING DISCIPLINE" in SYSTEM_INSTRUCTIONS
    assert "prefer edit_file" in SYSTEM_INSTRUCTIONS
    assert "verify the result" in SYSTEM_INSTRUCTIONS
    assert "ask the user" in SYSTEM_INSTRUCTIONS


def test_missing_desktop_gui_uses_terminal_game_fallback_without_retrying():
    app = object.__new__(TerminalCodeApp)
    app._waiting_game_gui_failed = True

    assert app._launch_waiting_game_window() is False
