from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from rich.console import Console
from rich.text import Text

from arc.foundation.constants import ARC_DIR, LOG_FILE

_HEADER = re.compile(
    r"^\[(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s+"
    r"(?P<level>DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+"
    r"(?P<logger>.*?)\s+(?P<message>.*)$"
)
_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_STYLES = {
    "DEBUG": "dim",
    "INFO": "green",
    "WARNING": "yellow",
    "ERROR": "red",
    "CRITICAL": "bold red",
}


@dataclass
class LogRecord:
    timestamp: datetime
    level: str
    logger: str
    lines: list[str] = field(default_factory=list)


@dataclass
class _Cursor:
    inode: int
    offset: int
    pending: bytes = b""
    accepted: bool = True


def parse_since(value: str | None) -> datetime | None:
    if value is None:
        return None
    match = re.fullmatch(r"\s*(\d+)\s*([smhd])\s*", value.lower())
    if not match:
        raise ValueError("--since must be a relative duration such as 30s, 10m, 2h or 1d.")
    amount = int(match.group(1))
    unit = match.group(2)
    delta = {
        "s": timedelta(seconds=amount),
        "m": timedelta(minutes=amount),
        "h": timedelta(hours=amount),
        "d": timedelta(days=amount),
    }[unit]
    return datetime.now() - delta


def _log_paths(service: str | None = None) -> list[Path]:
    core_path = Path(LOG_FILE).expanduser()
    paths: list[Path] = []
    if service is None or service.casefold() == "core":
        paths.extend((core_path, ARC_DIR / "arc-code-core.log"))
        if service is None:
            # Logs emitted by older releases before per-service files existed.
            paths.append(ARC_DIR / "workspace" / "arc.log")
    if service is None:
        paths.extend((ARC_DIR / "logs").glob("*.log") if (ARC_DIR / "logs").exists() else [])
    elif service.casefold() != "core":
        paths.append(ARC_DIR / "logs" / f"{service}.log")
        # The older Service Runner used one shared log file.
        paths.append(ARC_DIR / "workspace" / "arc.log")
    unique: dict[str, Path] = {}
    for path in paths:
        expanded = path.expanduser()
        unique[str(expanded.resolve(strict=False))] = expanded
    return sorted((path for path in unique.values() if path.is_file()), key=lambda item: str(item))


def _parse_header(line: str) -> tuple[datetime, str, str] | None:
    match = _HEADER.match(line)
    if not match:
        return None
    try:
        timestamp = datetime.strptime(match.group("timestamp"), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return timestamp, match.group("level"), match.group("logger").strip()


def _read_records(path: Path) -> list[LogRecord]:
    try:
        fallback_time = datetime.fromtimestamp(path.stat().st_mtime)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    records: list[LogRecord] = []
    current: LogRecord | None = None
    for line in lines:
        header = _parse_header(line)
        if header is not None:
            if current is not None:
                records.append(current)
            timestamp, level, logger = header
            current = LogRecord(timestamp, level, logger, [line])
        elif current is not None:
            current.lines.append(line)
        else:
            current = LogRecord(fallback_time, "INFO", path.stem, [line])
    if current is not None:
        records.append(current)
    return records


def _record_matches(
    record: LogRecord,
    *,
    level: str | None,
    since: datetime | None,
    service: str | None = None,
    shared_file: bool = False,
) -> bool:
    if level is not None and _LEVELS.get(record.level, 20) < _LEVELS[level]:
        return False
    if since is not None and record.timestamp < since:
        return False
    if service and shared_file and service.casefold() not in record.logger.casefold():
        return False
    return True


def _render(console: Console, record: LogRecord) -> None:
    style = _STYLES.get(record.level, "")
    for line in record.lines:
        console.print(Text(line, style=style))


def _tail(
    paths: list[Path],
    count: int,
    level: str | None,
    since: datetime | None,
    service: str | None = None,
) -> list[tuple[Path, LogRecord]]:
    found: list[tuple[Path, LogRecord]] = []
    for path in paths:
        for record in _read_records(path):
            if _record_matches(
                record,
                level=level,
                since=since,
                service=service,
                shared_file=path.name == "arc.log" and path.parent.name == "workspace",
            ):
                found.append((path, record))
    found.sort(key=lambda item: (item[1].timestamp, str(item[0])))
    return found[-count:] if count else []


def _follow(
    console: Console,
    service: str | None,
    level: str | None,
    since: datetime | None,
) -> None:
    cursors: dict[str, _Cursor] = {}
    for path in _log_paths(service):
        try:
            stat = path.stat()
        except OSError:
            continue
        cursors[str(path)] = _Cursor(stat.st_ino, stat.st_size)

    while True:
        paths = _log_paths(service)
        for path in paths:
            key = str(path)
            try:
                stat = path.stat()
            except OSError:
                continue
            cursor = cursors.get(key)
            if cursor is None or cursor.inode != stat.st_ino or stat.st_size < cursor.offset:
                cursor = _Cursor(stat.st_ino, 0)
                cursors[key] = cursor
            try:
                with path.open("rb") as file:
                    file.seek(cursor.offset)
                    chunk = file.read()
                    cursor.offset = file.tell()
            except OSError:
                continue
            if not chunk:
                continue
            data = cursor.pending + chunk
            complete = data.splitlines(keepends=True)
            cursor.pending = b""
            if complete and not complete[-1].endswith((b"\n", b"\r")):
                cursor.pending = complete.pop()
            for raw in complete:
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                header = _parse_header(line)
                if header is not None:
                    timestamp, record_level, _logger = header
                    cursor.accepted = _record_matches(
                        LogRecord(timestamp, record_level, _logger, [line]),
                        level=level,
                        since=since,
                        service=service,
                        shared_file=path.name == "arc.log" and path.parent.name == "workspace",
                    )
                if cursor.accepted:
                    style = _STYLES.get(header[1] if header else "", "")
                    console.print(Text(line, style=style))
        time.sleep(0.25)


def show_logs(
    *,
    lines: int = 50,
    follow: bool = False,
    service: str | None = None,
    level: str | None = None,
    since: str | None = None,
) -> None:
    """Display recent ARC logs and optionally follow files as they grow."""
    if lines < 0:
        raise ValueError("--lines must be zero or greater.")
    selected_level = level.upper() if level else None
    if selected_level is not None and selected_level not in _LEVELS:
        raise ValueError("--level must be DEBUG, INFO, WARNING, ERROR or CRITICAL.")
    since_time = parse_since(since)
    console = Console()
    paths = _log_paths(service)
    if not paths and not follow:
        console.print("[yellow]No ARC log files found.[/yellow] Start ARC or check LOG_FILE.")
        return

    records = _tail(paths, lines, selected_level, since_time, service=service)
    for _path, record in records:
        _render(console, record)
    if not follow:
        return
    if not paths:
        console.print("[dim]Waiting for ARC log files…[/dim]")
    console.print("[dim]Following ARC logs · Ctrl+C to stop[/dim]")
    try:
        _follow(console, service, selected_level, since_time)
    except KeyboardInterrupt:
        console.print("[dim]Stopped following logs.[/dim]")
