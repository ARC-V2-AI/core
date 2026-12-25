"""Prompt Toolkit + Rich terminal interface for ARC Code.

This module owns only terminal presentation and input. Agent orchestration,
tool execution, sessions, Memory, Notes, context budgeting and sandboxing are
delegated to :class:`AgentBridge` and the Inference Client SDK.
"""
from __future__ import annotations

import asyncio
import json
import os
import queue
import random
import re
import select
import shlex
import sys
import shutil
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from prompt_toolkit.application import Application
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.input.vt100 import Vt100Input, raw_mode
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.scrollable_pane import ScrollablePane
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea
from rich.console import Console
from rich.markdown import Markdown

from arc_v2_inference_client import AgentEvent, StreamEvent
from arc.code.workspace import is_sensitive_path
from .bridge import AgentBridge, Interaction
from .settings import CodeSettings




class SlashCommandCompleter(Completer):
    """Context-aware completion for ARC Code slash commands and their options."""

    COMMANDS = {
        "/help": "Show command help",
        "/settings": "Open or change settings",
        "/mode": "Set plan, build or auto mode",
        "/thinking": "Set model thinking effort",
        "/tools": "List active and available tools",
        "/status": "Show session and permission status",
        "/compact": "Compact the current context",
        "/attach": "Attach a workspace file",
        "/voice": "Start or stop voice recording",
        "/skills": "List discovered skills",
        "/commands": "List custom slash commands",
        "/checkpoints": "List recent file checkpoints",
        "/rewind": "Preview restoring the latest checkpoint",
        "/undo": "Alias for /rewind",
        "/clear": "Clear the current conversation",
        "/exit": "Exit ARC Code",
        "/quit": "Exit ARC Code",
    }

    def __init__(self, custom_commands: list[str] | tuple[str, ...] = ()) -> None:
        self.commands = dict(self.COMMANDS)
        for name in custom_commands:
            self.commands["/" + str(name)] = "Project slash command"
    VALUES = {
        "/mode": [("plan", "Read-only planning"), ("build", "Edit and execute with approval"), ("auto", "Autonomous workspace work")],
        "/thinking": [(value, f"{value.title()} reasoning effort") for value in ("auto", "none", "low", "medium", "high")],
        "/settings": [(value, "Change this setting") for value in ("memory", "notes", "mouse", "waiting_game", "voice_mode", "voice_key", "voice_language")],
    }
    SETTING_VALUES = {
        "memory": ["on", "off"],
        "notes": ["on", "off"],
        "mouse": ["on", "off"],
        "voice_mode": ["toggle", "press"],
        "voice_language": ["de", "en", "auto"],
        "waiting_game": ["on", "off"],
    }

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor.rsplit("\n", 1)[-1]
        if not text.startswith("/"):
            return

        if " " not in text:
            prefix = text.casefold()
            for command, description in self.commands.items():
                if command.startswith(prefix):
                    yield Completion(
                        command[len(text):],
                        start_position=-len(text),
                        display=command,
                        display_meta=description,
                    )
            return

        parts = text.split()
        command = parts[0].casefold()
        if command not in self.VALUES:
            return

        if command == "/settings":
            # While the first argument is being typed, complete setting names.
            # Once a setting and a space exist, complete that setting's values.
            if len(parts) == 1 or (len(parts) == 2 and not text.endswith(" ")):
                prefix = parts[-1].casefold() if len(parts) == 2 else ""
                options = self.VALUES[command]
            else:
                setting = parts[1].casefold() if len(parts) > 1 else ""
                options = self.SETTING_VALUES.get(setting, [])
                if setting == "voice_key":
                    return
                prefix = "" if text.endswith(" ") else parts[-1].casefold()
        else:
            prefix = "" if text.endswith(" ") else parts[-1].casefold()
            options = self.VALUES[command]

        for item in options:
            value, description = item if isinstance(item, tuple) else (item, "")
            if value.startswith(prefix):
                yield Completion(
                    value[len(prefix):],
                    start_position=-len(prefix),
                    display=value,
                    display_meta=description,
                )


class KittyVoiceInput(Vt100Input):
    """Translate Kitty key press/release reports into prompt_toolkit VT100 events."""

    def __init__(self, stdin, voice_key: str, on_release) -> None:
        parts = voice_key.casefold().split("-")
        if len(parts) != 2 or parts[0] != "c" or len(parts[1]) != 1 or not parts[1].isascii():
            raise ValueError("Press-to-record currently requires a Ctrl+letter key, e.g. c-r.")
        character = parts[1]
        self._kitty_voice_code = ord(character)
        self._kitty_voice_modifiers = 5  # Kitty modifier value: Ctrl (4) + 1.
        self._kitty_event_pattern = re.compile(
            r"\x1b\[(?:(?P<code>\d+);(?P<mods>\d+):(?P<event>[123])u|"
            r"(?P<sequence>\d+);(?P<seqmods>\d+):(?P<seqevent>[123])(?P<final>[ABCDHFZ~]))"
        )
        self._on_voice_release = on_release
        self._pending_input = ""
        self._kitty_partial = ""
        super().__init__(stdin)

    def set_pending_input(self, value: str) -> None:
        self._pending_input += value

    def _feed_kitty_functional_key(self, sequence: str, modifiers: int, final: str) -> None:
        if modifiers == 1:
            legacy = {
                ("1", "A"): "\x1b[A",
                ("1", "B"): "\x1b[B",
                ("1", "C"): "\x1b[C",
                ("1", "D"): "\x1b[D",
                ("1", "H"): "\x1b[H",
                ("1", "F"): "\x1b[F",
                ("1", "Z"): "\x1b[Z",
                ("2", "~"): "\x1b[2~",
                ("3", "~"): "\x1b[3~",
                ("5", "~"): "\x1b[5~",
                ("6", "~"): "\x1b[6~",
                ("7", "~"): "\x1b[7~",
                ("8", "~"): "\x1b[8~",
                ("1", "P"): "\x1bOP",
                ("1", "Q"): "\x1bOQ",
                ("1", "R"): "\x1bOR",
                ("1", "S"): "\x1bOS",
                ("11", "~"): "\x1b[11~",
                ("12", "~"): "\x1b[12~",
                ("13", "~"): "\x1b[13~",
                ("14", "~"): "\x1b[14~",
            }
            self.vt100_parser.feed(
                legacy.get((sequence, final), f"\x1b[{sequence}{final}")
            )
        else:
            self.vt100_parser.feed(f"\x1b[{sequence};{modifiers}{final}")

    def read_keys(self):
        data = self._pending_input + self._kitty_partial + self.stdin_reader.read()
        self._pending_input = ""
        self._kitty_partial = ""
        # Keep a trailing, incomplete CSI-u sequence until its final byte arrives.
        last_csi = data.rfind("\x1b[")
        if last_csi >= 0:
            suffix = data[last_csi:]
            if re.fullmatch(r"\x1b\[\d+;\d+:(?:[123])?", suffix):
                self._kitty_partial = suffix
                data = data[:last_csi]
        offset = 0
        for match in self._kitty_event_pattern.finditer(data):
            self.vt100_parser.feed(data[offset:match.start()])
            if match.group("final"):
                event_type = match.group("seqevent")
                if event_type in {"1", "2"} and not (
                    event_type == "2"
                    and match.group("sequence") == "1"
                    and int(match.group("seqmods")) == self._kitty_voice_modifiers
                ):
                    self._feed_kitty_functional_key(
                        match.group("sequence"),
                        int(match.group("seqmods")),
                        match.group("final"),
                    )
            else:
                key_code = int(match.group("code"))
                modifiers = int(match.group("mods"))
                event_type = match.group("event")
                if event_type in {"1", "2"} and not (
                    event_type == "2"
                    and key_code == self._kitty_voice_code
                    and modifiers == self._kitty_voice_modifiers
                ):
                    modifier_bits = modifiers - 1
                    if modifier_bits & 4 and 0x20 <= key_code <= 0x7E:
                        # Keep prompt_toolkit's existing Ctrl+letter key bindings.
                        self.vt100_parser.feed(chr(key_code & 0x1F))
                    elif key_code in {9, 13, 27, 127}:
                        self.vt100_parser.feed(
                            {9: "\t", 13: "\r", 27: "\x1b", 127: "\x7f"}[key_code]
                        )
                    elif 0 < key_code <= 0x10FFFF:
                        self.vt100_parser.feed(chr(key_code))
                elif (
                    event_type == "3"
                    and key_code == self._kitty_voice_code
                    and modifiers == self._kitty_voice_modifiers
                ):
                    # Run after prompt_toolkit processes key-down events from this read.
                    try:
                        asyncio.get_running_loop().call_soon(self._on_voice_release)
                    except RuntimeError:
                        self._on_voice_release()
            offset = match.end()
        self.vt100_parser.feed(data[offset:])
        result = self._buffer
        self._buffer = []
        return result


class TranscriptPane(ScrollablePane):
    """Scrollable transcript that follows new output until the user scrolls up."""

    def __init__(self, content) -> None:
        super().__init__(
            content,
            show_scrollbar=False,
            keep_cursor_visible=False,
            keep_focused_window_visible=False,
            height=Dimension(min=0, weight=1),
        )
        self.follow_latest = True
        self.max_scroll = 0
        self.viewport_height = 1

    def write_to_screen(self, screen, mouse_handlers, write_position, parent_style, erase_bg, z_index):
        virtual_height = self.content.preferred_height(
            write_position.width, self.max_available_height
        ).preferred
        self.viewport_height = max(1, write_position.height)
        self.max_scroll = max(0, virtual_height - self.viewport_height)
        if self.follow_latest:
            self.vertical_scroll = self.max_scroll
        else:
            self.vertical_scroll = min(self.vertical_scroll, self.max_scroll)
        return super().write_to_screen(
            screen, mouse_handlers, write_position, parent_style, erase_bg, z_index
        )

    def scroll_by(self, lines: int) -> None:
        if lines < 0:
            self.follow_latest = False
        self.vertical_scroll = max(0, min(self.max_scroll, self.vertical_scroll + int(lines)))
        if self.vertical_scroll >= self.max_scroll:
            self.follow_latest = True

    def scroll_page_up(self) -> None:
        step = max(5, getattr(self, "viewport_height", 12) - 2)
        self.scroll_by(-step)

    def scroll_to_top(self) -> None:
        self.follow_latest = False
        self.vertical_scroll = 0

    def scroll_page_down(self) -> None:
        step = max(5, getattr(self, "viewport_height", 12) - 2)
        self.scroll_by(step)

    def scroll_to_latest(self) -> None:
        self.follow_latest = True
        self.vertical_scroll = self.max_scroll


@dataclass(slots=True)
class DisplayEntry:
    kind: str
    content: str = ""
    identifier: str = field(default_factory=lambda: uuid.uuid4().hex)
    label: str = ""
    state: str = ""
    arguments: Any = None
    result: Any = None
    error: str | None = None
    duration_ms: float | None = None
    expanded: bool = False
    result_truncated: bool = False


class TerminalCodeApp:
    """Small coding-agent terminal UI with a single input and transcript."""

    def __init__(self, workspace: Path, url: str | None = None) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.settings = CodeSettings.load()
        self._events: queue.Queue[tuple[str, Any]] | None = None
        self._worker: threading.Thread | None = None
        self._busy = False
        self._cancel_requested = False
        self._turn_started_at = 0.0
        self._last_activity_at = 0.0
        self._runtime_metrics: dict[str, float] = {}
        self._waiting_game_state: str | None = None
        self._waiting_game_question: tuple[int, int, str] | None = None
        self._waiting_game_answer: int | None = None
        self._waiting_game_score = 0
        self._waiting_game_feedback = ""
        self._waiting_game_offer_dismissed = False
        self._waiting_game_process: subprocess.Popen[str] | None = None
        self._waiting_game_writer_lock = threading.Lock()
        self._waiting_game_reader: threading.Thread | None = None
        self._waiting_game_paused = False
        self._waiting_game_gui_failed = False
        self._rewind_confirmation: dict[str, Any] | None = None
        self._pending_interaction: Interaction | None = None
        self._recording: subprocess.Popen[bytes] | None = None
        self._recording_path: Path | None = None
        self._recording_started = 0.0
        self._transcribing = False
        self._context_prompt: int | None = None
        self._context_window: int = self.settings.context_limit
        self._context_remaining: int | None = None
        self._task_phase = "READY"
        self._permissions = {"shell": False, "network": False}
        self._entries: list[DisplayEntry] = []
        self._tool_entries: dict[str, DisplayEntry] = {}
        self._current_text: DisplayEntry | None = None
        self._current_reasoning: DisplayEntry | None = None
        self._attachments: list[Path] = []
        self._session_tokens = {"prompt": 0, "completion": 0, "total": 0}
        self._settings_menu = False
        self._settings_pending: str | None = None
        self._voice_key = self.settings.voice_key
        self._voice_binding_warning: str | None = None
        self._voice_mode_active = self.settings.voice_mode
        self._kitty_input: KittyVoiceInput | None = None
        self._kitty_protocol_enabled = False
        if self.settings.voice_mode == "press":
            try:
                self._kitty_input = KittyVoiceInput(
                    sys.stdin, self._voice_key, self._on_voice_key_release
                )
            except (ValueError, OSError):
                self._voice_mode_active = "toggle"

        self.bridge = AgentBridge(
            self.workspace,
            settings=self.settings,
            emit=self._emit_bridge_event,
            request_interaction=self._request_interaction,
            runtime_url=url,
        )

        self.input_area = TextArea(
            text="",
            multiline=True,
            focusable=True,
            height=Dimension(min=1, preferred=3, max=6),
            prompt="› ",
            scrollbar=False,
            wrap_lines=True,
            style="class:input",
            completer=SlashCommandCompleter([
                item["name"]
                for item in getattr(self.bridge, "custom_command_names", lambda: [])()
            ]),
            complete_while_typing=True,
        )
        self.completion_control = FormattedTextControl(self._render_completions)
        self.key_bindings = self._build_key_bindings()
        self.output_control = FormattedTextControl(self._render_transcript, focusable=True)
        self.transcript_pane = TranscriptPane(
            Window(
                self.output_control,
                wrap_lines=True,
                always_hide_cursor=True,
                style="class:output",
            )
        )
        self.header_control = FormattedTextControl(self._render_header)
        self.status_control = FormattedTextControl(self._render_status)
        self.interaction_control = FormattedTextControl(self._render_interaction)
        root = HSplit([
            Window(self.header_control, height=1, style="class:header"),
            Window(height=1, char="─", style="class:separator"),
            self.transcript_pane,
            Window(self.interaction_control, height=Dimension(min=0, preferred=5, max=9)),
            Window(height=1, char="─", style="class:separator"),
            self.input_area.window,
            Window(self.completion_control, height=1, style="class:completion"),
            Window(self.status_control, height=1, style="class:status"),
        ])
        self.application: Application[Any] = Application(
            layout=Layout(root, focused_element=self.input_area.window),
            key_bindings=self.key_bindings,
            input=self._kitty_input,
            style=Style.from_dict({
                "header": "bold #8bd5ff",
                "separator": "#34445a",
                "output": "#d7deea",
                "input": "bg:#172033 #f2f5fa",
                "status": "#9aa9bd",
                "completion": "#b9a2ff",
                "user": "bold #d7deea",
                "assistant": "bold #86efac",
                "tool": "bold #80c8ff",
                "tool-done": "#86efac",
                "tool-failed": "#fca5a5",
                "reasoning": "#b9a2ff",
                "muted": "#8292a8",
                "warning": "#fbbf24",
                "interaction": "bold #fbbf24",
                "recording": "bold #fb7185",
            }),
            full_screen=True,
            mouse_support=self.settings.mouse_enabled,
            erase_when_done=False,
            min_redraw_interval=0.03,
            max_render_postpone_time=0.03,
            refresh_interval=0.15,
        )

    def _build_key_bindings(self) -> KeyBindings:
        bindings = KeyBindings()

        @bindings.add("enter")
        def _submit(event) -> None:
            self._handle_input(self.input_area.text)

        @bindings.add("tab")
        def _complete_or_indent(event) -> None:
            buffer = event.current_buffer
            state = buffer.complete_state
            if state is not None and state.current_completion is not None:
                buffer.apply_completion(state.current_completion)
            elif self.input_area.text.startswith("/"):
                buffer.start_completion(select_first=True)
            else:
                buffer.insert_text("    ")

        @bindings.add("c-j")
        def _newline(event) -> None:
            self.input_area.buffer.insert_text("\n")

        @bindings.add("c-c")
        def _cancel_or_clear(event) -> None:
            if self._pending_interaction is not None:
                pending, self._pending_interaction = self._pending_interaction, None
                pending.resolve("cancel" if pending.kind == "question" else "deny")
                self._add_info("Pending interaction cancelled.")
            elif self._busy:
                self._cancel_requested = True
                self.bridge.agent.cancel()
                self._add_info("Cancellation requested…")
            else:
                self.input_area.buffer.reset()

        @bindings.add("c-d")
        def _exit(event) -> None:
            if not self.input_area.text.strip() and not self._busy:
                event.app.exit()

        @bindings.add(self._voice_key)
        def _voice(event) -> None:
            self._toggle_voice_recording()

        # Global, eager bindings prevent the focused input TextArea from
        # consuming transcript-navigation keys.
        @bindings.add("pageup", eager=True, is_global=True)
        def _scroll_up(event) -> None:
            self.transcript_pane.scroll_page_up()
            self.application.invalidate()

        @bindings.add("pagedown", eager=True, is_global=True)
        def _scroll_down(event) -> None:
            self.transcript_pane.scroll_page_down()
            self.application.invalidate()

        @bindings.add("c-up", eager=True, is_global=True)
        def _scroll_line_up(event) -> None:
            self.transcript_pane.scroll_by(-3)
            self.application.invalidate()

        @bindings.add("c-down", eager=True, is_global=True)
        def _scroll_line_down(event) -> None:
            self.transcript_pane.scroll_by(3)
            self.application.invalidate()

        @bindings.add("<scroll-up>", eager=True, is_global=True)
        def _mouse_scroll_up(event) -> None:
            self.transcript_pane.scroll_by(-3)
            self.application.invalidate()

        @bindings.add("<scroll-down>", eager=True, is_global=True)
        def _mouse_scroll_down(event) -> None:
            self.transcript_pane.scroll_by(3)
            self.application.invalidate()

        @bindings.add("c-end", eager=True, is_global=True)
        def _scroll_latest(event) -> None:
            self.transcript_pane.scroll_to_latest()
            self.application.invalidate()

        @bindings.add("c-home", eager=True, is_global=True)
        def _scroll_absolute_top(event) -> None:
            self.transcript_pane.scroll_to_top()
            self.application.invalidate()

        @bindings.add("c-l", eager=True, is_global=True)
        def _redraw(event) -> None:
            self.transcript_pane.scroll_to_latest()
            self.application.invalidate()

        @bindings.add("up")
        def _history_up(event) -> None:
            if not self.input_area.text:
                event.app.layout.focus(self.input_area.window)
                return
            event.current_buffer.cursor_up()

        return bindings

    def _emit_bridge_event(self, event: dict[str, Any]) -> None:
        if self._events is not None:
            self._events.put_nowait(("bridge", event))
            if self.application.is_running:
                self.application.invalidate()

    def _request_interaction(self, interaction: Interaction) -> None:
        if self._events is None:
            interaction.resolve("deny")
            return
        self._events.put_nowait(("interaction", interaction))
        if self.application.is_running:
            self.application.invalidate()
        interaction.wait()

    async def run(self) -> None:
        self._events = queue.Queue()
        if self.settings.voice_mode == "press":
            if self._kitty_input is not None and self._probe_kitty_key_release_support():
                sys.stdout.write("\x1b[>3u")
                sys.stdout.flush()
                self._kitty_protocol_enabled = True
                self._voice_mode_active = "press"
                self._add_info("Voice mode · press and hold the configured key to record.")
            else:
                self._voice_mode_active = "toggle"
                self._add_warning(
                    "This terminal does not report Kitty key-release events; using toggle recording instead."
                )
        pump = asyncio.create_task(self._event_pump())
        try:
            await self.application.run_async()
        finally:
            pump.cancel()
            if self._recording is not None:
                self._stop_recording_process()
            self._close_waiting_game_window()
            if self._kitty_protocol_enabled:
                sys.stdout.write("\x1b[<u")
                sys.stdout.flush()
                self._kitty_protocol_enabled = False
            self.bridge.close()

    async def _event_pump(self) -> None:
        assert self._events is not None
        while True:
            changed = False
            for _ in range(250):
                try:
                    kind, payload = self._events.get_nowait()
                except queue.Empty:
                    break
                if kind == "sdk":
                    self._handle_sdk_event(payload)
                elif kind == "bridge":
                    self._handle_bridge_event(payload)
                elif kind == "interaction":
                    self._pending_interaction = payload
                    self._add_info(f"Waiting for you · {payload.title}")
                elif kind == "game_window":
                    self._handle_waiting_game_window_event(payload)
                elif kind == "worker_done":
                    self._send_waiting_game_window_event({"type": "agent_done"})
                    self._busy = False
                    self._task_phase = "READY"
                    self._waiting_game_state = None
                    self._waiting_game_question = None
                    self._waiting_game_answer = None
                    if isinstance(payload, dict):
                        result_text = str(payload.get("result") or "")
                        if result_text and self._current_text is not None and not self._current_text.content.strip():
                            self._current_text.content = result_text
                        error = payload.get("error")
                    else:
                        error = payload
                    if self._current_text is not None and not self._current_text.content.strip():
                        if self._current_text in self._entries:
                            self._entries.remove(self._current_text)
                    self._current_text = None
                    self._current_reasoning = None
                    if error:
                        self._add_warning(str(error))
                    else:
                        self._add_info("Turn complete.")
                elif kind == "voice_text":
                    self._transcribing = False
                    transcript = str(payload or "").strip()
                    if transcript:
                        current = self.input_area.text.rstrip()
                        self.input_area.text = (current + ("\n" if current else "") + transcript)
                        self.input_area.buffer.cursor_position = len(self.input_area.text)
                        self._add_info("Voice transcription ready · review and press Enter.")
                    else:
                        self._add_warning("No speech was recognized.")
                elif kind == "voice_error":
                    self._transcribing = False
                    self._add_warning(str(payload))
                elif kind == "info":
                    self._add_info(str(payload))
                elif kind == "warning":
                    self._add_warning(str(payload))
                changed = True
            now = time.monotonic()
            if (
                self._busy
                and self.settings.waiting_game_enabled
                and not self._waiting_game_offer_dismissed
                and self._waiting_game_state is None
                and self._pending_interaction is None
                and self._waiting_game_process is None
                and not self._waiting_game_gui_failed
                and self._last_activity_at
                and now - self._last_activity_at >= 18.0
            ):
                if not self._launch_waiting_game_window():
                    self._waiting_game_state = "offer"
                    self._waiting_game_feedback = (
                        "The separate game window is unavailable. Play here? [y/n]"
                    )
                changed = True
            pulse = (
                (self._recording is not None and self._recording.poll() is None)
                or self._transcribing
                or self._busy
            )
            if changed or pulse:
                self.application.invalidate()
            await asyncio.sleep(0.20 if pulse else 0.05)

    def _handle_waiting_game_window_event(self, payload: Any) -> None:
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        process, event = payload
        if process is not self._waiting_game_process or not isinstance(event, dict):
            return
        kind = str(event.get("type") or "")
        if kind == "error":
            self._waiting_game_process = None
            self._waiting_game_paused = False
            self._waiting_game_gui_failed = True
            self._waiting_game_state = "offer" if self._busy else None
            self._waiting_game_offer_dismissed = False
            self._waiting_game_feedback = (
                "The desktop game window could not start. Play here? [y/n]"
            )
            self._add_warning(
                "Separate game window unavailable: "
                + str(event.get("message") or "unknown GUI error")
                + ". Using the terminal fallback."
            )
        elif kind == "closed":
            self._waiting_game_process = None
            self._waiting_game_paused = False
            self._waiting_game_state = None
            self._waiting_game_offer_dismissed = True
        elif kind == "started":
            self._waiting_game_state = None
            self._waiting_game_paused = False
            self._add_info("Waiting mini-game opened in its own window.")
        elif kind == "paused":
            self._waiting_game_paused = True
        elif kind == "resumed":
            self._waiting_game_paused = False
        elif kind == "dismissed":
            self._waiting_game_state = None
            self._waiting_game_offer_dismissed = True
            self._add_info("Waiting mini-game dismissed.")
        elif kind == "answer" and event.get("correct"):
            score = event.get("score")
            if isinstance(score, int):
                self._add_info(f"Mini-game · score {score}")

    def _handle_bridge_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "agent_event":
            self._handle_sdk_event(event.get("event"))
        elif kind == "warning":
            self._add_warning(str(event.get("message", "Warning")))
        elif kind == "info":
            self._add_info(str(event.get("message", "")))
        elif kind == "review":
            review = event.get("review") or {}
            self._add_info("Auto Review · " + ("APPROVED" if review.get("approved") else "REJECTED"))
            self._add_info(str(review.get("reason", "")))
        elif kind == "permission":
            permission = str(event.get("permission") or "")
            if permission in self._permissions:
                self._permissions[permission] = bool(event.get("enabled"))
        elif kind == "checkpoint_saved":
            checkpoint = event.get("checkpoint") or {}
            files = checkpoint.get("files") or []
            self._add_info(f"Checkpoint saved · {len(files)} file(s) · /rewind to inspect.")

    def _record_runtime_metrics(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        candidate = payload.get("runtime_metrics") or payload.get("metrics") or payload.get("details") or payload
        if not isinstance(candidate, dict):
            return
        aliases = {
            "queue_wait_ms": ("queue_wait_ms", "queue_ms"),
            "prefill_ms": ("prefill_ms", "prompt_eval_ms"),
            "ttft_ms": ("ttft_ms", "time_to_first_token_ms"),
            "tokens_per_second": ("tokens_per_second", "generation_tokens_per_second"),
        }
        for label, keys in aliases.items():
            value = next((candidate[key] for key in keys if key in candidate), None)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                number = float(value)
                if 0 <= number < 1_000_000_000:
                    self._runtime_metrics[label] = number

    def _handle_sdk_event(self, event: Any) -> None:
        now = time.monotonic()
        game_process = getattr(self, "_waiting_game_process", None)
        last_activity = getattr(self, "_last_activity_at", 0.0)
        if game_process is not None and last_activity and now - last_activity >= 2.0:
            self._send_waiting_game_window_event({"type": "agent_activity"})
            self._waiting_game_paused = True
        self._last_activity_at = now
        if isinstance(event, StreamEvent):
            data = event.data if isinstance(event.data, dict) else {}
            self._record_runtime_metrics(data)
            if event.text or event.reasoning:
                self._task_phase = "GENERATING"
            if event.text:
                # A response-text segment closes the preceding reasoning block.
                self._current_reasoning = None
                if self._current_text is None:
                    self._current_text = DisplayEntry("assistant")
                    self._entries.append(self._current_text)
                self._current_text.content = (self._current_text.content + event.text)[-60_000:]
            if event.reasoning:
                if self._current_reasoning is None:
                    self._current_reasoning = DisplayEntry(
                        "reasoning", label="Model reasoning", expanded=False
                    )
                    self._entries.append(self._current_reasoning)
                self._current_reasoning.content = (
                    self._current_reasoning.content + event.reasoning
                )[-20_000:]
            usage = data.get("usage")
            if isinstance(usage, dict):
                self._update_usage(usage)
            return
        if not isinstance(event, AgentEvent):
            return
        data = dict(event.data or {})
        self._record_runtime_metrics(data)
        if event.type == "tool_call_started":
            # Tool boundaries split reasoning into distinct, independently
            # collapsible blocks instead of one transcript-wide paragraph.
            self._current_reasoning = None
            self._current_text = None
            self._task_phase = "TOOL"
            call_id = str(data.get("call_id") or uuid.uuid4().hex)
            entry = self._tool_entries.get(call_id)
            if entry is None:
                if self._current_text is not None and not self._current_text.content.strip():
                    if self._current_text in self._entries:
                        self._entries.remove(self._current_text)
                self._current_text = None
                entry = DisplayEntry(
                    "tool",
                    identifier=call_id,
                    label=str(data.get("name") or "tool"),
                    state="RUNNING",
                    arguments=data.get("arguments"),
                    expanded=False,
                )
                self._tool_entries[call_id] = entry
                self._entries.append(entry)
            else:
                entry.state = "RUNNING"
                entry.arguments = data.get("arguments", entry.arguments)
        elif event.type == "tool_call_completed":
            call_id = str(data.get("call_id") or "")
            entry = self._tool_entries.get(call_id)
            if entry is not None:
                success = bool(data.get("success", not data.get("has_error", False)))
                entry.state = "DONE" if success else "FAILED"
                entry.result = data.get("result_preview", data.get("result"))
                entry.result_truncated = bool(data.get("result_truncated", False))
                if data.get("error"):
                    entry.error = str(data.get("error"))
                elif data.get("has_error"):
                    entry.error = "Tool execution failed. See the agent response for details."
                entry.duration_ms = data.get("duration_ms")
        elif event.type == "tool_call_incomplete":
            self._add_warning("Tool call was incomplete; the SDK is recovering the request.")
        elif event.type == "task_phase_changed":
            self._task_phase = str(data.get("phase") or self._task_phase).upper()
        elif event.type == "context_usage_updated":
            self._context_prompt = self._safe_int(data.get("prompt_tokens"))
            self._context_window = self._safe_int(data.get("context_window")) or self.settings.context_limit
            self._context_remaining = self._safe_int(data.get("remaining_tokens"))
        elif event.type in {"context_compaction_started", "context_manual_compaction_requested"}:
            self._task_phase = "COMPACTING"
        elif event.type == "context_compaction_completed":
            self._task_phase = "READY"
            self._add_info("Context compacted.")
        elif event.type in {"context_compaction_failed", "context_reseed_failed"}:
            self._add_warning(str(data.get("message") or "Context compaction failed."))

    def _update_usage(self, usage: dict[str, Any]) -> None:
        prompt = self._safe_int(usage.get("prompt_tokens"))
        completion = self._safe_int(usage.get("completion_tokens"))
        total = self._safe_int(usage.get("total_tokens")) or (prompt + completion)
        self._session_tokens["prompt"] = prompt
        self._session_tokens["completion"] = completion
        self._session_tokens["total"] = total
        self._context_prompt = prompt
        # Preserve the context window reported by the SDK's context-inspection
        # event; usage-only telemetry must not replace it with a UI preference.
        if not self._context_window:
            self._context_window = self.settings.context_limit
        self._context_remaining = max(0, self._context_window - prompt)

    @staticmethod
    def _safe_int(value: Any) -> int | None:
        try:
            return max(0, int(value)) if value is not None else None
        except (TypeError, ValueError, OverflowError):
            return None

    def _add_info(self, message: str) -> None:
        self._entries.append(DisplayEntry("info", content=message))
        self._trim_entries()

    def _add_warning(self, message: str) -> None:
        self._entries.append(DisplayEntry("warning", content=message))
        self._trim_entries()

    def _trim_entries(self) -> None:
        if len(self._entries) > 160:
            removed = self._entries[:-160]
            self._entries = self._entries[-160:]
            for entry in removed:
                self._tool_entries.pop(entry.identifier, None)

    def _toggle_card(self, identifier: str) -> None:
        for entry in self._entries:
            if entry.identifier == identifier:
                entry.expanded = not entry.expanded
                self.application.invalidate()
                return

    def _handle_card_mouse_event(self, mouse_event: Any, identifier: str) -> None:
        """Toggle a transcript card on mouse-up, never on hover or mouse-down."""
        if getattr(mouse_event, "event_type", None) == MouseEventType.MOUSE_UP:
            self._toggle_card(identifier)

    def _rich_fragments(self, text: str) -> list[tuple[str, str]]:
        if not text:
            return []
        stream = StringIO()
        width = shutil.get_terminal_size((100, 24)).columns - 4
        console = Console(
            file=stream,
            force_terminal=True,
            color_system="truecolor",
            width=max(40, width),
            highlight=False,
            soft_wrap=True,
        )
        console.print(Markdown(text))
        return list(to_formatted_text(ANSI(stream.getvalue())))

    @staticmethod
    def _render_json(value: Any, limit: int = 6_000) -> str:
        if value is None:
            return "—"
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                pass
        try:
            rendered = json.dumps(value, ensure_ascii=False, indent=2, default=str)
        except (TypeError, ValueError):
            rendered = str(value)
        if len(rendered) > limit:
            rendered = rendered[:limit] + chr(10) + "… [truncated]"
        return rendered

    def _render_completions(self):
        line = self.input_area.buffer.document.text_before_cursor.rsplit(chr(10), 1)[-1]
        if not line.startswith("/"):
            return []
        options = list(
            SlashCommandCompleter().get_completions(
                Document(self.input_area.buffer.document.text_before_cursor), None
            )
        )
        if not options:
            return [("class:muted", " No matching command options")]
        visible = options[:6]
        fragments = [("class:muted", " Suggestions  ")]
        for index, option in enumerate(visible):
            if index:
                fragments.append(("class:muted", "   "))
            fragments.append(("class:completion", str(option.display_text)))
        if len(options) > len(visible):
            fragments.append(("class:muted", f"   +{len(options) - len(visible)}"))
        fragments.append(("class:muted", "    Tab to complete"))
        return fragments

    def _render_transcript(self):
        fragments: list[Any] = []
        for entry in self._entries:
            if entry.kind == "user":
                fragments.extend([("class:user", "\n› "), ("", entry.content + "\n")])
            elif entry.kind == "assistant":
                fragments.extend([("class:assistant", "\nARC\n")])
                fragments.extend(self._rich_fragments(entry.content))
                fragments.append(("", "\n"))
            elif entry.kind == "reasoning":
                fragments.append((
                    "class:reasoning",
                    f"\nModel reasoning  {len(entry.content)} chars",
                    lambda mouse_event, key=entry.identifier: self._handle_card_mouse_event(mouse_event, key),
                ))
                if entry.expanded:
                    fragments.extend([("", "\n"), *self._rich_fragments(entry.content), ("", "\n")])
            elif entry.kind == "tool":
                style = "class:tool-failed" if entry.state == "FAILED" else (
                    "class:tool-done" if entry.state == "DONE" else "class:tool"
                )
                duration = f"  {entry.duration_ms:.0f} ms" if entry.duration_ms is not None else ""
                tool_has_details = (
                    entry.arguments is not None or entry.result is not None or entry.error is not None
                )
                tool_fragment = (
                    style,
                    f"\n{entry.label}  {entry.state}{duration}",
                )
                if tool_has_details:
                    fragments.append((
                        *tool_fragment,
                        lambda mouse_event, key=entry.identifier: self._handle_card_mouse_event(mouse_event, key),
                    ))
                else:
                    fragments.append(tool_fragment)
                if entry.expanded:
                    if entry.arguments:
                        fragments.extend([("class:muted", "\n  ARGUMENTS\n"), ("", self._render_json(entry.arguments) + "\n")])
                    if entry.error:
                        fragments.extend([("class:tool-failed", "  ERROR\n"), ("", entry.error + "\n")])
                    elif entry.result is not None:
                        result_label = "  RESULT (preview truncated)" if entry.result_truncated else "  RESULT"
                        fragments.extend([("class:muted", result_label + "\n"), ("", self._render_json(entry.result) + "\n")])
            elif entry.kind == "warning":
                fragments.extend([("class:warning", "\n! "), ("", entry.content + "\n")])
            else:
                fragments.extend([("class:muted", "\n· "), ("", entry.content + "\n")])
        if self._current_reasoning is not None and not self._current_reasoning.content:
            fragments.append(("class:muted", "\nThinking…"))
        return fragments

    def _render_header(self):
        return [
            ("class:header", " ARC CODE "),
            ("class:muted", f"  {self.workspace.name}  "),
            ("class:tool", self.settings.mode.upper()),
        ]

    def _render_interaction(self):
        request = self._pending_interaction
        pieces: list[tuple[str, str]] = []
        if request is not None:
            pieces.extend([
                ("class:interaction", f"\n{request.title}\n"),
                ("", request.message + "\n"),
            ])
            if request.detail:
                pieces.append(("class:muted", request.detail + "\n"))
            if request.options:
                pieces.append(("class:interaction", "  " + "   ".join(
                    f"{index + 1}) {option.replace('_', ' ').title()}"
                    for index, option in enumerate(request.options)
                ) + "\n"))
            pieces.append(("class:muted", "Enter a choice or response · /cancel to decline\n"))
        elif self._rewind_confirmation is not None:
            files = self._rewind_confirmation.get("files") or []
            pieces.extend([
                ("class:interaction", "\nRestore the latest ARC checkpoint?\n"),
                ("", "\n".join(f"  · {path}" for path in files[:12]) + ("\n" if files else "")),
                ("class:muted", "Type yes to restore, or no to cancel. Conflicting external edits will be left untouched.\n"),
            ])
        elif self._waiting_game_state == "offer":
            pieces.extend([
                ("class:interaction", "\nWAITING MINI-GAME\n"),
                ("", self._waiting_game_feedback + "\n"),
                ("class:muted", "Type y to play or n to dismiss. Inference continues either way.\n"),
            ])
        elif self._waiting_game_state == "quiz":
            question = self._waiting_game_question or (0, 0, "+")
            pieces.extend([
                ("class:interaction", "\nQUICK MATH · score " + str(self._waiting_game_score) + "\n"),
                ("", f"{question[0]} {question[2]} {question[1]} = ?\n"),
                ("class:muted", (self._waiting_game_feedback + "\n") if self._waiting_game_feedback else ""),
                ("class:muted", "Enter an answer · q to stop. The model keeps working.\n"),
            ])
        return pieces

    def _render_status(self):
        if self._recording is not None and self._recording.poll() is None:
            elapsed = max(0, int(time.monotonic() - self._recording_started))
            left = f"REC {elapsed // 60:02d}:{elapsed % 60:02d}"
        elif self._transcribing:
            left = "Transcribing voice"
        elif self._pending_interaction:
            left = "Waiting for your decision"
        elif self._busy:
            now = time.monotonic()
            elapsed = max(0, int(now - self._turn_started_at)) if self._turn_started_at else 0
            frames = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
            spinner = frames[int(now * 8) % len(frames)]
            phase = self._task_phase if self._task_phase != "READY" else "PREPARING"
            left = f"{spinner} {phase} {elapsed:02d}s"
            metrics = []
            if "queue_wait_ms" in self._runtime_metrics:
                metrics.append(f"queue {self._runtime_metrics['queue_wait_ms'] / 1000:.1f}s")
            if "prefill_ms" in self._runtime_metrics:
                metrics.append(f"prefill {self._runtime_metrics['prefill_ms'] / 1000:.1f}s")
            if "ttft_ms" in self._runtime_metrics:
                metrics.append(f"TTFT {self._runtime_metrics['ttft_ms'] / 1000:.1f}s")
            if "tokens_per_second" in self._runtime_metrics:
                metrics.append(f"{self._runtime_metrics['tokens_per_second']:.1f} tok/s")
            if metrics:
                left += " · " + " ".join(metrics)
        else:
            left = "Ready"
        if self._context_prompt is None:
            context = "CTX —"
        else:
            percentage = int(self._context_prompt / max(1, self._context_window) * 100)
            context = f"CTX {self._context_prompt:,}/{self._context_window:,} {percentage}%"
        permissions = (
            f"SHELL {'ON' if self._permissions['shell'] else 'OFF'}"
            f"  NET {'ON' if self._permissions['network'] else 'OFF'}"
        )
        navigation = "PgUp/PgDn scroll · Ctrl+End latest" if self.transcript_pane.follow_latest else "New output paused · Ctrl+End latest"
        voice = f"{self._voice_key.upper()} voice"
        return [
            (
                "class:recording" if left.startswith("REC") else "class:status",
                f" {left}   {context}   {permissions}   {voice}   {navigation} ",
            )
        ]

    def _handle_input(self, raw: str) -> None:
        value = raw.strip()
        if not value:
            return
        self.input_area.text = ""
        if self._pending_interaction is not None:
            self._resolve_interaction(value)
            return
        if self._rewind_confirmation is not None:
            answer = value.casefold()
            checkpoint = self._rewind_confirmation
            self._rewind_confirmation = None
            if answer in {"y", "yes", "restore"}:
                try:
                    result = self.bridge.rewind_checkpoint(str(checkpoint.get("id") or ""))
                    self._add_info(f"Rewind complete · restored {len(result['restored'])} file(s).")
                    if result["conflicts"]:
                        self._add_warning("Skipped files changed since the checkpoint: " + ", ".join(result["conflicts"]))
                    if result["errors"]:
                        self._add_warning("Rewind errors: " + "; ".join(result["errors"]))
                except Exception as exc:
                    self._add_warning(f"Rewind failed: {type(exc).__name__}: {exc}")
            else:
                self._add_info("Rewind cancelled.")
            self.application.invalidate()
            return
        if self._busy and (self._waiting_game_state is not None or value.casefold() == "/game"):
            self._handle_waiting_game_input(value)
            self.application.invalidate()
            return
        if self._settings_pending is not None:
            key, self._settings_pending = self._settings_pending, None
            self._handle_settings([key, value])
            self.application.invalidate()
            return
        if self._busy:
            self._add_warning("The agent is working. Wait for the current turn or press Ctrl+C to cancel.")
            return
        if self._settings_menu and value in {"1", "2", "3", "4", "5", "6"}:
            self._handle_settings([value])
            self.application.invalidate()
            return
        if value.startswith("/"):
            self._handle_command(value)
            self.application.invalidate()
            return
        self._settings_menu = False
        self._submit_prompt(value)

    def _resolve_interaction(self, value: str) -> None:
        request = self._pending_interaction
        if request is None:
            return
        normalized = value.strip()
        if normalized.casefold() in {"/cancel", "cancel", "q"}:
            selected = "cancel" if request.kind == "question" else "deny"
        elif request.kind == "question":
            if not request.options:
                selected = normalized
            else:
                selected = self._choose_option(normalized, request.options)
                if selected is None:
                    self._add_warning("Invalid choice. Enter the option number or its text.")
                    return
        else:
            aliases = {
                "y": "allow", "yes": "allow", "1": "allow", "allow": "allow",
                "n": "deny", "no": "deny", "2": "deny", "deny": "deny",
                "r": "review", "3": "review", "review": "review",
            }
            selected = aliases.get(normalized.casefold())
            if selected not in request.options:
                self._add_warning("Choose an available option: " + ", ".join(request.options))
                return
        self._pending_interaction = None
        request.resolve(selected)
        self._add_info("Response submitted.")
        self.application.invalidate()

    @staticmethod
    def _choose_option(value: str, options: tuple[str, ...]) -> str | None:
        normalized = value.casefold()
        if normalized.isdigit():
            index = int(normalized) - 1
            return options[index] if 0 <= index < len(options) else None
        return next((option for option in options if option.casefold() == normalized), None)

    def _submit_prompt(self, prompt: str, *, display_prompt: str | None = None) -> None:
        self._worker = threading.Thread(
            target=self._run_agent_turn, args=(prompt,), daemon=True, name="arc-code-agent"
        )
        self._busy = True
        self._cancel_requested = False
        self._turn_started_at = time.monotonic()
        self._last_activity_at = self._turn_started_at
        self._runtime_metrics.clear()
        self._task_phase = "PREPARING"
        self._waiting_game_state = None
        self._waiting_game_question = None
        self._waiting_game_answer = None
        self._waiting_game_score = 0
        self._waiting_game_feedback = ""
        self._waiting_game_offer_dismissed = False
        self._waiting_game_paused = False
        self._waiting_game_gui_failed = False
        self._send_waiting_game_window_event({"type": "agent_started"})
        self._entries.append(DisplayEntry("user", content=display_prompt or prompt))
        self._current_text = DisplayEntry("assistant")
        self._entries.append(self._current_text)
        self._trim_entries()
        self._worker.start()
        self.application.invalidate()

    def _run_agent_turn(self, prompt: str) -> None:
        try:
            attachments, cleaned = self._extract_dropped_paths(prompt)
            if attachments:
                blocks = self._read_attachments(attachments)
                if blocks:
                    prompt = cleaned + "\n\nATTACHED FILE CONTENT\n" + "\n\n".join(blocks)
            for event in self.bridge.stream(prompt):
                if self._events is not None:
                    self._events.put_nowait(("sdk", event))
        except Exception as exc:
            if self._events is not None:
                self._events.put_nowait(("worker_done", {"error": f"{type(exc).__name__}: {exc}"}))
            return
        result = getattr(self.bridge.agent.last_result, "text", "") if self.bridge.agent.last_result else ""
        if self._events is not None:
            self._events.put_nowait(("worker_done", {"result": result}))

    def _extract_dropped_paths(self, prompt: str) -> tuple[list[Path], str]:
        paths: list[Path] = []
        kept: list[str] = []
        for line in prompt.splitlines():
            # File managers commonly paste one quoted path per line or several
            # quoted paths separated by spaces. Parse a line as dropped files
            # only when every token resolves to an existing file.
            try:
                tokens = shlex.split(line.strip())
            except ValueError:
                tokens = []
            token_paths: list[Path] = []
            for token in tokens:
                parsed = urlparse(token)
                candidate_text = unquote(parsed.path) if parsed.scheme == "file" else token
                candidate = Path(candidate_text).expanduser()
                try:
                    if not candidate.is_file():
                        token_paths = []
                        break
                    token_paths.append(candidate.resolve())
                except OSError:
                    token_paths = []
                    break
            if token_paths and len(token_paths) == len(tokens):
                for candidate in token_paths:
                    if candidate not in paths:
                        paths.append(candidate)
                continue
            candidate_text = line.strip().strip('"').strip("'")
            parsed = urlparse(candidate_text)
            if parsed.scheme == "file":
                candidate_text = unquote(parsed.path)
            candidate = Path(candidate_text).expanduser()
            try:
                if candidate.is_file():
                    resolved = candidate.resolve()
                    if resolved not in paths:
                        paths.append(resolved)
                    continue
            except OSError:
                pass
            kept.append(line)
        return paths, "\n".join(kept).strip()

    def _report_message(self, kind: str, message: str) -> None:
        if self._events is not None:
            self._events.put_nowait((kind, message))
        elif kind == "warning":
            self._add_warning(message)
        else:
            self._add_info(message)

    def _read_attachments(self, paths: list[Path]) -> list[str]:
        blocks: list[str] = []
        total_chars = 0
        for path in paths[:5]:
            if path.stat().st_size > 20 * 1024 * 1024:
                self._report_message("warning", f"Attachment skipped (over 20 MiB): {path.name}")
                continue
            if is_sensitive_path(path):
                self._report_message("warning", f"Attachment skipped (sensitive path): {path.name}")
                continue
            try:
                processed = self.bridge.client.files.read(path, profile="agent", compression_level=1)
                extracted = str(getattr(processed, "text", "") or "").strip()
                budget = max(0, 20_000 - total_chars)
                if not budget:
                    break
                extracted = extracted[:budget]
                total_chars += len(extracted)
                blocks.append(
                    f"[ATTACHED FILE: {path.name} | {getattr(processed, 'detected_kind', 'file')} | "
                    f"{getattr(processed, 'mime_type', 'unknown')}]\n{extracted}\n[END ATTACHMENT]"
                )
                self._attachments.append(path)
                self._report_message("info", f"Attached {path.name}")
            except Exception as exc:
                self._report_message(
                    "warning",
                    f"Could not read attachment {path.name}: {type(exc).__name__}: {exc}",
                )
        return blocks

    def _handle_command(self, command: str) -> None:
        try:
            parts = shlex.split(command)
        except ValueError as exc:
            self._add_warning(str(exc))
            return
        name = parts[0].casefold()
        args = parts[1:]
        if name in {"/exit", "/quit"}:
            if self._busy:
                self._add_warning("Wait for the running task or press Ctrl+C to cancel it first.")
            else:
                self.application.exit()
        elif name == "/help":
            self._add_info(
                "Commands: /help · /settings · /mode plan|build|auto · /thinking auto|none|low|medium|high "
                "· /tools · /status · /skills · /commands · /checkpoints · /rewind · /compact · /attach PATH · /voice · /clear · /exit"
            )
        elif name == "/mode":
            if not args:
                self._add_info("Mode: " + self.settings.mode)
            else:
                try:
                    self.bridge.set_mode(args[0].casefold())
                    self.settings.save()
                    self._add_info("Mode set to " + self.settings.mode.upper())
                except ValueError as exc:
                    self._add_warning(str(exc))
        elif name == "/thinking":
            if not args:
                self._add_info("Thinking: " + self.settings.thinking)
            elif args[0].casefold() in {"auto", "none", "low", "medium", "high"}:
                self.settings.thinking = args[0].casefold()
                self.settings.save()
                self._add_info("Thinking effort: " + self.settings.thinking)
            else:
                self._add_warning("Usage: /thinking auto|none|low|medium|high")
        elif name == "/settings":
            self._handle_settings(args)
        elif name == "/tools":
            active = set(self.bridge.agent.available_tool_names)
            capability_for_tool = {
                tool_name: capability
                for capability, names in self.bridge._capability_tools.items()
                for tool_name in names
            }
            lines = ["Core tools"]
            for tool_name in self.bridge._base_tools:
                lines.append(f"  {tool_name:<24} LOADED")
            lines.append("On-demand tools")
            for tool_name in self.bridge.agent.tools:
                if tool_name in self.bridge._base_tools:
                    continue
                capability = capability_for_tool.get(tool_name)
                if tool_name in active:
                    state = "LOADED"
                elif capability:
                    state = f"ON REQUEST · {capability}"
                else:
                    state = "REGISTERED"
                if tool_name == "run_command" and tool_name in active and not self._permissions["shell"]:
                    state = "LOADED · SHELL PROMPT ON USE"
                if tool_name == "install_dependency" and tool_name in active and not self._permissions["network"]:
                    state = "LOADED · SHELL + NETWORK PROMPT ON USE"
                lines.append(f"  {tool_name:<24} {state}")
            lines.append("browser_inspect is loaded; external URLs trigger a Network prompt.")
            self._add_info("\n".join(lines))
        elif name == "/status":
            self._add_info(
                f"Mode: {self.settings.mode}\nThinking: {self.settings.thinking}\n"
                f"Memory: {'on' if self.settings.memory_enabled else 'off'} · "
                f"Notes: {'on' if self.settings.notes_enabled else 'off'}\n"
                f"Shell: {'granted for this session' if self._permissions['shell'] else 'off'} · "
                f"Network: {'granted for this session' if self._permissions['network'] else 'off'}\n"
                f"Session: {self.bridge.session_id}\nWorkspace: {self.workspace}"
            )
        elif name == "/compact":
            if self._busy:
                self._add_warning("Wait until the current turn finishes before compacting.")
            else:
                try:
                    result = self.bridge.compact()
                    self._add_info("Context compacted." if result.get("compacted") else "No complete old turns were available to compact.")
                except Exception as exc:
                    self._add_warning(f"Compaction failed: {exc}")
        elif name == "/attach":
            if not args:
                self._add_warning("Usage: /attach /path/to/file")
            else:
                paths = [Path(item).expanduser().resolve() for item in args]
                blocks = self._read_attachments(paths)
                if blocks:
                    self.input_area.text = self.input_area.text + "\n" + "\n".join(blocks)
                    self._add_info(f"Prepared {len(blocks)} attachment(s).")
        elif name == "/voice":
            self._toggle_voice_recording()
        elif name == "/skills":
            builtins = ["frontend", "debugging", "testing", "visual_qa", "git_review", "documentation", "research"]
            custom = self.bridge.custom_skills()
            lines = ["Built-in skills: " + ", ".join(builtins)]
            lines.extend(f"{item['name']} — {item['description']}" for item in custom)
            self._add_info("\n".join(lines))
        elif name == "/commands":
            custom = self.bridge.custom_command_names()
            if not custom:
                self._add_info("No custom commands found. Add Markdown files under .claude/commands/.")
            else:
                self._add_info("\n".join(
                    f"/{item['name']} — {item['description'] or 'Custom project command'}"
                    for item in custom
                ))
        elif name == "/checkpoints":
            checkpoints = self.bridge.checkpoint_list()
            if not checkpoints:
                self._add_info("No ARC file checkpoints are available for this workspace.")
            else:
                self._add_info("\n".join(
                    f"{'RESTORED' if item['restored'] else 'AVAILABLE'} · {item['id']} · "
                    f"{item['label'][:64]} · {len(item['files'])} file(s)"
                    for item in checkpoints
                ))
        elif name in {"/rewind", "/undo"}:
            checkpoint = self.bridge.checkpoint_latest()
            if checkpoint is None:
                self._add_info("No unrestored checkpoint is available.")
            else:
                self._rewind_confirmation = checkpoint
                self.application.invalidate()
        elif name == "/game":
            if self._busy:
                self._start_waiting_game()
            else:
                self._add_info("The waiting game is available while ARC is processing a request.")
        elif name == "/clear":
            if self._busy:
                self._add_warning("Cannot clear an active turn.")
            else:
                self.bridge.agent.reset()
                self.transcript_pane.scroll_to_latest()
                self._entries.clear()
                self._tool_entries.clear()
                self._current_text = None
                self._add_info("Conversation cleared. Notes for this task were reset by the SDK.")
        else:
            expanded = self.bridge.expand_custom_command(name.lstrip("/"), args)
            if expanded:
                self._submit_prompt(expanded, display_prompt=command)
            else:
                self._add_warning(f"Unknown command: {name}. Type /help or /commands.")

    def _handle_settings(self, args: list[str]) -> None:
        if not args:
            self._settings_menu = True
            self._add_info(
                "Settings\n"
                f"1) Memory        {'ON' if self.settings.memory_enabled else 'OFF'}\n"
                f"2) Notes         {'ON' if self.settings.notes_enabled else 'OFF'}\n"
                f"3) Mouse         {'ON' if self.settings.mouse_enabled else 'OFF'}\n"
                f"4) Voice mode    {self.settings.voice_mode.upper()}\n"
                f"5) Voice key     {self.settings.voice_key}\n"
                f"6) Voice language {self.settings.voice_language}\n"
                f"7) Waiting game  {'ON' if self.settings.waiting_game_enabled else 'OFF'}\n"
                "Enter a number to toggle/select, or use /settings <name> <value>."
            )
            return
        if len(args) == 1 and self._settings_menu and args[0] in {"1", "2", "3", "7"}:
            key = {
                "1": "memory_enabled", "2": "notes_enabled",
                "3": "mouse_enabled", "7": "waiting_game_enabled",
            }[args[0]]
            current = bool(getattr(self.settings, key))
            value = "off" if current else "on"
            args = [key.removesuffix("_enabled"), value]
        elif len(args) == 1 and self._settings_menu and args[0] in {"4", "5", "6"}:
            key = {"4": "voice_mode", "5": "voice_key", "6": "voice_language"}[args[0]]
            self._settings_pending = key
            self._add_info(f"Enter a value for {key}:")
            return
        if len(args) != 2:
            self._add_warning("Usage: /settings <memory|notes|mouse|waiting_game|voice_mode|voice_key|voice_language> <value>")
            return
        key = args[0].casefold()
        aliases = {
            "memory": "memory_enabled", "notes": "notes_enabled",
            "mouse": "mouse_enabled", "waiting_game": "waiting_game_enabled",
        }
        key = aliases.get(key, key)
        try:
            self._voice_binding_warning = None
            value = CodeSettings.update_value(self.settings, key, args[1])
            if key == "memory_enabled":
                self.bridge.update_feature("memory", self.settings.memory_enabled)
            elif key == "notes_enabled":
                self.bridge.update_feature("notes", self.settings.notes_enabled)
            elif key == "mouse_enabled":
                self.application.mouse_support = self.settings.mouse_enabled
            elif key == "voice_key":
                self._voice_binding_warning = "Voice key changes take effect after restarting arc code."
            elif key == "voice_mode":
                self._voice_binding_warning = (
                    "Voice mode changes take effect after restarting arc code. Press mode uses Kitty Keyboard Protocol and falls back to toggle when unsupported."
                )
            self.settings.save()
            self._settings_menu = False
            self._add_info(f"{key} = {value}")
            if self._voice_binding_warning:
                self._add_warning(self._voice_binding_warning)
        except ValueError as exc:
            self._add_warning(str(exc))


    def _next_waiting_question(self) -> None:
        first = random.randint(3, 24)
        second = random.randint(2, 19)
        operation = random.choice(("+", "-"))
        answer = first + second if operation == "+" else first - second
        self._waiting_game_question = (first, second, operation)
        self._waiting_game_answer = answer

    def _send_waiting_game_window_event(self, event: dict[str, Any]) -> None:
        process = self._waiting_game_process
        if process is None or process.poll() is not None or process.stdin is None:
            return
        try:
            with self._waiting_game_writer_lock:
                process.stdin.write(json.dumps(event, ensure_ascii=False) + "\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass

    def _read_waiting_game_window(self, process: subprocess.Popen[str]) -> None:
        try:
            if process.stdout is not None:
                for line in process.stdout:
                    try:
                        event = json.loads(line)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if self._events is not None and isinstance(event, dict):
                        self._events.put_nowait(("game_window", (process, event)))
        finally:
            try:
                return_code = process.wait()
            except Exception:
                return_code = None
            if self._events is not None:
                self._events.put_nowait((
                    "game_window", (process, {"type": "closed", "returncode": return_code})
                ))

    def _launch_waiting_game_window(self) -> bool:
        if getattr(self, "_waiting_game_gui_failed", False):
            return False
        current = self._waiting_game_process
        if current is not None and current.poll() is None:
            return True
        script = Path(__file__).with_name("game_window.py")
        if not script.is_file():
            return False
        try:
            process = subprocess.Popen(
                [sys.executable, "-u", str(script)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except (OSError, ValueError):
            return False
        self._waiting_game_process = process
        self._waiting_game_offer_dismissed = False
        self._waiting_game_reader = threading.Thread(
            target=self._read_waiting_game_window,
            args=(process,),
            daemon=True,
            name="arc-code-game-window",
        )
        self._waiting_game_reader.start()
        return True

    def _close_waiting_game_window(self) -> None:
        process = self._waiting_game_process
        self._waiting_game_process = None
        if process is None or process.poll() is not None:
            return
        try:
            with self._waiting_game_writer_lock:
                if process.stdin is not None:
                    process.stdin.write('{"type":"shutdown"}\n')
                    process.stdin.flush()
            process.wait(timeout=1.0)
        except (BrokenPipeError, OSError, ValueError, subprocess.TimeoutExpired):
            try:
                process.terminate()
                process.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()

    def _start_waiting_game(self) -> None:
        if self._launch_waiting_game_window():
            self._waiting_game_state = None
            self.application.invalidate()
            return
        # Headless or minimal installations retain the original in-terminal game.
        self._waiting_game_state = "quiz"
        self._waiting_game_score = 0
        self._waiting_game_feedback = "Quick arithmetic. Quit with q."
        self._next_waiting_question()

    def _handle_waiting_game_input(self, value: str) -> None:
        normalized = value.strip().casefold()
        if normalized == "/game" or (self._waiting_game_state == "offer" and normalized in {"y", "yes", "play"}):
            self._start_waiting_game()
            return
        if self._waiting_game_state == "offer":
            if normalized in {"n", "no", "skip", "q"}:
                self._waiting_game_state = None
                self._waiting_game_offer_dismissed = True
                self._add_info("Waiting game dismissed. ARC continues working.")
            else:
                self._add_warning("Type y to play or n to dismiss the waiting game.")
            return
        if self._waiting_game_state == "quiz":
            if normalized in {"q", "quit", "exit", "/skip"}:
                self._waiting_game_state = None
                self._waiting_game_offer_dismissed = True
                self._add_info(f"Waiting game closed · score {self._waiting_game_score}.")
                return
            try:
                guess = int(normalized)
            except ValueError:
                self._add_warning("Enter an integer answer or q to stop.")
                return
            if guess == self._waiting_game_answer:
                self._waiting_game_score += 1
                self._waiting_game_feedback = "Correct. +1 point."
            else:
                self._waiting_game_feedback = f"Not quite; the answer was {self._waiting_game_answer}."
            self._next_waiting_question()

    def _on_voice_key_release(self) -> None:
        if self._voice_mode_active == "press" and self._recording is not None:
            self._toggle_voice_recording()

    def _probe_kitty_key_release_support(self) -> bool:
        """Query Kitty keyboard support before enabling key-release reporting."""
        if self._kitty_input is None or not sys.stdin.isatty() or not sys.stdout.isatty():
            return False
        descriptor = self._kitty_input.fileno()
        data = ""
        try:
            with raw_mode(descriptor):
                sys.stdout.write("\x1b[?u")
                sys.stdout.flush()
                readable, _, _ = select.select([descriptor], [], [], 0.15)
                if readable:
                    data = os.read(descriptor, 256).decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return False
        response = re.search(r"\x1b\[\?(\d+)u", data)
        if response is None:
            self._kitty_input.set_pending_input(data)
            return False
        self._kitty_input.set_pending_input(data[:response.start()] + data[response.end():])
        return True

    def _toggle_voice_recording(self) -> None:
        if self._transcribing:
            self._add_info("Voice transcription is already running.")
            return
        if self._recording is not None and self._recording.poll() is None:
            path = self._recording_path
            self._stop_recording_process()
            if path is not None:
                threading.Thread(
                    target=self._transcribe_voice, args=(path,), daemon=True,
                    name="arc-code-transcription",
                ).start()
            return
        recorder = shutil.which("arecord")
        if recorder:
            command = [recorder, "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav"]
        else:
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                self._add_warning("Voice recording needs arecord or ffmpeg. Install alsa-utils or ffmpeg.")
                return
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "pulse",
                "-i", "default", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-y",
            ]
        directory = self.workspace / ".arc" / "recordings"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"voice-{uuid.uuid4().hex[:12]}.wav"
        command.append(str(path))
        try:
            self._recording = subprocess.Popen(
                command, cwd=self.workspace, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            self._add_warning(f"Could not start microphone recording: {exc}")
            return
        self._recording_path = path
        self._recording_started = time.monotonic()
        self._add_info("● Recording… press the voice key again to stop.")

    def _stop_recording_process(self) -> None:
        process, self._recording = self._recording, None
        if process is not None and process.poll() is None:
            try:
                process.send_signal(signal.SIGINT)
                process.wait(timeout=4)
            except Exception:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        self._transcribing = True
        self._recording_started = 0.0
        self.application.invalidate()

    def _transcribe_voice(self, path: Path) -> None:
        try:
            language = None if self.settings.voice_language == "auto" else self.settings.voice_language
            result = self.bridge.client.audio.transcribe(path, language=language)
            text_value = str(getattr(result, "text", "") or "").strip()
            if self._events is not None:
                self._events.put_nowait(("voice_text", text_value))
        except Exception as exc:
            if self._events is not None:
                self._events.put_nowait(("voice_error", f"Voice transcription failed: {type(exc).__name__}: {exc}"))
        finally:
            path.unlink(missing_ok=True)

    def _render_footer(self):
        return []

    def _add_user(self, text: str) -> None:
        self._entries.append(DisplayEntry("user", content=text))
        self._trim_entries()

    def _handle_sdk_agent_completion(self) -> None:
        result = getattr(self.bridge.agent.last_result, "text", "") if self.bridge.agent.last_result else ""
        if result and self._current_text is not None and not self._current_text.content.strip():
            self._current_text.content = result

    def _render(self):
        return []


def run_app(workspace: Path, url: str | None = None) -> None:
    app = TerminalCodeApp(workspace, url)
    asyncio.run(app.run())
