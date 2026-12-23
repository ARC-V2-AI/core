from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from arc.code.terminal.app import DisplayEntry, KittyVoiceInput, TerminalCodeApp, TranscriptPane
from arc.code.terminal.bridge import AgentBridge, Interaction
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
    assert "lambda mouse_event, key=entry.identifier: self._toggle_card(key)" in source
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
    assert "self._get_sandbox().start_process(command, cwd=guest_cwd)" in source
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

