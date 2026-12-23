"""Persistent user preferences for the ARC Code terminal frontend."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


_DEFAULT_SETTINGS_DIR = Path(
    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
) / "arc" / "code"


@dataclass(slots=True)
class CodeSettings:
    """User-facing preferences; permission grants are deliberately not persisted."""

    mode: str = "build"
    thinking: str = "medium"
    context_limit: int = 16_384
    max_output_tokens: int = 2_048
    max_tool_call_tokens: int = 4_096
    memory_enabled: bool = True
    notes_enabled: bool = True
    mouse_enabled: bool = True
    voice_key: str = "c-r"
    voice_mode: str = "toggle"
    voice_language: str = "de"

    @classmethod
    def load(cls, path: Path | None = None) -> "CodeSettings":
        target = path or (_DEFAULT_SETTINGS_DIR / "settings.json")
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, json.JSONDecodeError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        allowed = {field for field in cls.__dataclass_fields__}
        values = {key: value for key, value in raw.items() if key in allowed}
        settings = cls(**values)
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.mode not in {"plan", "build", "auto"}:
            self.mode = "build"
        if self.thinking not in {"auto", "none", "low", "medium", "high"}:
            self.thinking = "medium"
        if self.voice_mode not in {"toggle", "press"}:
            self.voice_mode = "toggle"
        if not isinstance(self.voice_key, str) or not self.voice_key.strip():
            self.voice_key = "c-r"
        self.context_limit = max(4_096, min(int(self.context_limit), 262_144))
        self.max_output_tokens = max(128, min(int(self.max_output_tokens), 16_384))
        self.max_tool_call_tokens = max(256, min(int(self.max_tool_call_tokens), 16_384))
        if self.voice_language not in {"de", "en", "auto"}:
            self.voice_language = "de"

    def save(self, path: Path | None = None) -> Path:
        self.validate()
        target = path or (_DEFAULT_SETTINGS_DIR / "settings.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)
        return target

    @classmethod
    def update_value(cls, settings: "CodeSettings", key: str, value: str) -> str:
        """Validate one interactive setting update and return its user-facing value."""
        boolean_fields = {"memory_enabled", "notes_enabled", "mouse_enabled"}
        if key in boolean_fields:
            normalized = value.casefold()
            if normalized not in {"on", "off", "true", "false", "1", "0"}:
                raise ValueError(f"{key} expects on or off")
            setattr(settings, key, normalized in {"on", "true", "1"})
        elif key == "mode":
            if value not in {"plan", "build", "auto"}:
                raise ValueError("mode must be plan, build or auto")
            settings.mode = value
        elif key == "thinking":
            if value not in {"auto", "none", "low", "medium", "high"}:
                raise ValueError("thinking must be auto, none, low, medium or high")
            settings.thinking = value
        elif key == "voice_key":
            if not value.strip() or len(value) > 24:
                raise ValueError("voice_key must be a prompt_toolkit key name, for example c-r")
            settings.voice_key = value.strip().casefold()
        elif key == "voice_mode":
            if value not in {"toggle", "press"}:
                raise ValueError("voice_mode must be toggle or press")
            settings.voice_mode = value
        elif key == "voice_language":
            if value not in {"de", "en", "auto"}:
                raise ValueError("voice_language must be de, en or auto")
            settings.voice_language = value
        elif key in {"context_limit", "max_output_tokens", "max_tool_call_tokens"}:
            try:
                setattr(settings, key, int(value))
            except ValueError as exc:
                raise ValueError(f"{key} expects an integer") from exc
            settings.validate()
        else:
            raise ValueError(f"Unknown setting: {key}")
        settings.validate()
        return str(getattr(settings, key))
