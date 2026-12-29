from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from rich.console import Console
from rich.text import Text

from arc.theme import ARC_CORE_RICH_THEME

from arc.foundation.constants import ARC_DIR, CONTROL_SOCKET, LOG_FILE

_HEADER = re.compile(
    r"^\[(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s+"
    r"(?P<level>DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+"
    r"(?P<logger>.*?)\s+(?P<message>.*)$"
)
_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_STYLES = {
    "DEBUG": "arc.log.debug",
    "INFO": "arc.log.info",
    "WARNING": "arc.log.warning",
    "ERROR": "arc.log.error",
    "CRITICAL": "arc.log.critical",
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
    level: str = "INFO"


def _emit_json(payload: object) -> None:
    """Write one JSON value/JSONL event to stdout."""
    print(json.dumps(payload, ensure_ascii=False))


def _record_payload(source: str, record: LogRecord) -> dict[str, object]:
    first_line = record.lines[0] if record.lines else ""
    match = _HEADER.match(first_line)
    return {
        "source": source,
        "timestamp": record.timestamp.isoformat(),
        "level": record.level,
        "logger": record.logger,
        "message": match.group("message") if match else first_line,
        "lines": record.lines,
    }


def _socket_record_payload(payload: dict[str, object]) -> dict[str, object]:
    lines_value = payload.get("lines")
    lines = [str(line) for line in lines_value] if isinstance(lines_value, list) else []
    first_line = lines[0] if lines else ""
    match = _HEADER.match(first_line)
    parsed = _parse_header(first_line)
    source = str(payload.get("source", "unknown"))
    return {
        "source": source,
        "timestamp": parsed[0].isoformat() if parsed else None,
        "level": str(payload.get("level", parsed[1] if parsed else "INFO")),
        "logger": parsed[2] if parsed else source,
        "message": match.group("message") if match else first_line,
        "lines": lines,
    }


def _line_payload(source: str, level: str, line: str) -> dict[str, object]:
    match = _HEADER.match(line)
    parsed = _parse_header(line)
    return {
        "ok": True,
        "type": "line",
        "source": source,
        "timestamp": parsed[0].isoformat() if parsed else None,
        "level": parsed[1] if parsed else level,
        "logger": parsed[2] if parsed else None,
        "message": match.group("message") if match else line,
        "line": line,
    }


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
    if service is not None and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", service):
        raise ValueError("Invalid service ID for --service.")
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
    *,
    json_output: bool = False,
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
                    cursor.level = record_level
                    cursor.accepted = _record_matches(
                        LogRecord(timestamp, record_level, _logger, [line]),
                        level=level,
                        since=since,
                        service=service,
                        shared_file=path.name == "arc.log" and path.parent.name == "workspace",
                    )
                if cursor.accepted:
                    if json_output:
                        _emit_json(_line_payload(path.stem, cursor.level, line))
                    else:
                        style = _STYLES.get(header[1] if header else "", "")
                        console.print(Text(line, style=style))
        time.sleep(0.25)


async def _show_logs_from_socket(
    *,
    lines: int,
    follow: bool,
    service: str | None,
    level: str | None,
    since: str | None,
    json_output: bool = False,
) -> bool:
    """Use Pulse's control socket for live logs; return False when unavailable."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(CONTROL_SOCKET)),
            timeout=1.5,
        )
    except (FileNotFoundError, ConnectionError, OSError, TimeoutError):
        return False

    console = Console(theme=ARC_CORE_RICH_THEME)
    request = {
        "command": "logs",
        "lines": lines,
        "follow": follow,
        "service": service,
        "level": level,
        "since": since,
    }
    connected = False
    records: list[dict[str, object]] = []
    try:
        writer.write((json.dumps(request) + "\n").encode("utf-8"))
        await writer.drain()
        while True:
            data = await reader.readline()
            if not data:
                return connected
            try:
                payload = json.loads(data)
            except (TypeError, ValueError):
                continue
            if not payload.get("ok"):
                if not connected:
                    return False
                if json_output:
                    raise ValueError(str(payload.get("error", "unknown error")))
                console.print(f"[red]ARC log stream error:[/red] {payload.get('error', 'unknown error')}")
                return True
            connected = True
            kind = payload.get("type")
            if kind == "begin":
                if json_output and follow:
                    _emit_json({"ok": True, "type": "begin", "files": int(payload.get("files", 0))})
                elif int(payload.get("files", 0)) == 0 and not follow and not json_output:
                    console.print("[yellow]No ARC log files found.[/yellow] Start ARC or check LOG_FILE.")
            elif kind == "record":
                if json_output:
                    record = _socket_record_payload(payload)
                    if follow:
                        _emit_json({"ok": True, "type": "record", **record})
                    else:
                        records.append(record)
                else:
                    style = _STYLES.get(str(payload.get("level", "INFO")), "")
                    for line in payload.get("lines", []):
                        console.print(Text(str(line), style=style))
            elif kind == "line":
                if json_output:
                    _emit_json(_line_payload(
                        str(payload.get("source", "unknown")),
                        str(payload.get("level", "INFO")),
                        str(payload.get("line", "")),
                    ))
                else:
                    style = _STYLES.get(str(payload.get("level", "INFO")), "")
                    console.print(Text(str(payload.get("line", "")), style=style))
            elif kind == "ready":
                if json_output:
                    _emit_json({"ok": True, "type": "ready", "files": int(payload.get("files", 0))})
                else:
                    if int(payload.get("files", 0)) == 0:
                        console.print("[dim]Waiting for ARC log entries…[/dim]")
                    console.print("[dim]Following ARC logs via Pulse socket · Ctrl+C to stop[/dim]")
            elif kind == "end":
                if json_output:
                    _emit_json({"ok": True, "records": records})
                return True
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


def show_logs(
    *,
    lines: int = 50,
    follow: bool = False,
    service: str | None = None,
    level: str | None = None,
    since: str | None = None,
    json_output: bool = False,
) -> None:
    """Display recent ARC logs and optionally follow files as they grow."""
    if lines < 0:
        raise ValueError("--lines must be zero or greater.")
    selected_level = level.upper() if level else None
    if selected_level is not None and selected_level not in _LEVELS:
        raise ValueError("--level must be DEBUG, INFO, WARNING, ERROR or CRITICAL.")
    since_time = parse_since(since)
    console = Console(theme=ARC_CORE_RICH_THEME)
    try:
        if asyncio.run(_show_logs_from_socket(
            lines=lines,
            follow=follow,
            service=service,
            level=selected_level,
            since=since,
            json_output=json_output,
        )):
            return
    except KeyboardInterrupt:
        if json_output:
            _emit_json({"ok": True, "interrupted": True})
        else:
            console.print("[dim]Stopped following logs.[/dim]")
        return

    paths = _log_paths(service)
    if not paths and not follow:
        if json_output:
            _emit_json({"ok": True, "records": []})
        else:
            console.print("[yellow]No ARC log files found.[/yellow] Start ARC or check LOG_FILE.")
        return

    records = _tail(paths, lines, selected_level, since_time, service=service)
    if json_output:
        if follow:
            for path, record in records:
                _emit_json({"ok": True, "type": "record", **_record_payload(path.stem, record)})
            _emit_json({"ok": True, "type": "ready", "files": len(paths)})
        else:
            _emit_json({
                "ok": True,
                "records": [_record_payload(path.stem, record) for path, record in records],
            })
    else:
        for _path, record in records:
            _render(console, record)
    if not follow:
        return
    if not json_output:
        if not paths:
            console.print("[dim]Waiting for ARC log files…[/dim]")
        console.print("[dim]Following ARC logs · Ctrl+C to stop[/dim]")
    try:
        _follow(console, service, selected_level, since_time, json_output=json_output)
    except KeyboardInterrupt:
        if json_output:
            _emit_json({"ok": True, "interrupted": True})
        else:
            console.print("[dim]Stopped following logs.[/dim]")
