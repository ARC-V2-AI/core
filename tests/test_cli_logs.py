from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from arc.cli import logs


def test_parse_since_supports_journalctl_style_durations():
    before = datetime.now()
    parsed = logs.parse_since("10m")
    after = datetime.now()
    assert parsed is not None
    assert before - timedelta(minutes=10) <= parsed <= after - timedelta(minutes=10)
    assert logs.parse_since("2h") is not None
    assert logs.parse_since("1d") is not None
    assert logs.parse_since(None) is None


@pytest.mark.parametrize("value", ["soon", "-5m", "5w", "1.5h", ""])
def test_parse_since_rejects_unsupported_durations(value):
    with pytest.raises(ValueError):
        logs.parse_since(value)


def test_log_header_parser_reads_default_arc_formatter():
    parsed = logs._parse_header(
        "[2026-12-21 11:30:45] WARNING  arc.pulse.manager        Service restarted"
    )
    assert parsed is not None
    timestamp, level, logger_name = parsed
    assert timestamp == datetime(2026, 12, 21, 11, 30, 45)
    assert level == "WARNING"
    assert logger_name == "arc.pulse.manager"


def test_tail_merges_service_files_and_filters_by_level_and_since(tmp_path, monkeypatch):
    core_log = tmp_path / "arc.log"
    runtime_log = tmp_path / "logs" / "inference-runtime.log"
    runtime_log.parent.mkdir()
    core_log.write_text(
        "[2026-12-21 11:29:00] INFO     boot                     ARC startup\n"
        "[2026-12-21 11:30:00] ERROR    boot                     Startup failed\n",
        encoding="utf-8",
    )
    runtime_log.write_text(
        "[2026-12-21 11:29:30] INFO     runtime                  Model loaded\n"
        "[2026-12-21 11:30:30] WARNING  runtime                  Queue waiting\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(logs, "ARC_DIR", tmp_path)
    monkeypatch.setattr(logs, "LOG_FILE", core_log)

    paths = logs._log_paths()
    results = logs._tail(paths, 10, "WARNING", datetime(2026, 12, 21, 11, 29, 0))

    assert len(results) == 2
    assert results[0][1].level == "ERROR"
    assert results[1][1].level == "WARNING"
    assert results[1][0].name == "inference-runtime.log"


def test_service_filter_selects_dedicated_log_file(tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "ARC_DIR", tmp_path)
    monkeypatch.setattr(logs, "LOG_FILE", tmp_path / "arc.log")
    service_log = tmp_path / "logs" / "memory.log"
    service_log.parent.mkdir()
    service_log.write_text(
        "[2026-12-21 11:30:30] INFO     memory                   Ready\n",
        encoding="utf-8",
    )

    assert logs._log_paths("memory") == [service_log]


def test_shared_legacy_log_is_filtered_by_service_name():
    record = logs.LogRecord(datetime(2026, 12, 21, 11, 30), "INFO", "inference-runtime", ["line"])
    assert logs._record_matches(record, level=None, since=None, service="inference-runtime", shared_file=True)
    assert not logs._record_matches(record, level=None, since=None, service="memory", shared_file=True)
