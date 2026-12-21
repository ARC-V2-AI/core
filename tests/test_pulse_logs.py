from __future__ import annotations

import asyncio
import json
from datetime import datetime

from arc.cli import logs
from arc.pulse.pulse import Pulse


class _MemoryWriter:
    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.parts.append(data)

    async def drain(self) -> None:
        return None


def test_pulse_streams_recent_logs_over_control_socket(monkeypatch, tmp_path):
    async def run():
        core_log = tmp_path / "arc.log"
        core_log.write_text(
            "[2026-12-21 11:30:45] ERROR    arc.boot                  Startup failed\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(logs, "ARC_DIR", tmp_path)
        monkeypatch.setattr(logs, "LOG_FILE", core_log)

        pulse = Pulse.__new__(Pulse)
        writer = _MemoryWriter()
        await pulse._stream_logs(
            asyncio.StreamReader(),
            writer,
            {"lines": 10, "level": "ERROR", "follow": False},
        )

        messages = [json.loads(part) for part in writer.parts]
        assert messages[0]["type"] == "begin"
        assert messages[0]["files"] == 1
        records = [message for message in messages if message["type"] == "record"]
        assert len(records) == 1
        assert records[0]["level"] == "ERROR"
        assert "Startup failed" in records[0]["lines"][0]
        assert messages[-1]["type"] == "end"

    asyncio.run(run())
