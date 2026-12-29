from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import defaultdict
from datetime import UTC, datetime

from arc_service.types import ProcessOutcome, ServiceStatus

from arc.forge.runtime import RuntimeBootstrap, VirtualEnvManager
from arc.foundation.constants import (
    ARC_DIR,
    MAX_UNHEALTHY_SERVICE_CHECKS,
    WAIT_ON_DEPENDENCIES,
)
from arc.foundation.service import ServiceState
from arc.pulse.communication import CommunicationBroker
from arc.pulse.configLoader import ConfigLoader
from arc.pulse.manager import ServiceManager
from arc.pulse.registry import ServiceRegistry

logger = logging.getLogger(__name__)

CONTROL_SOCKET = ARC_DIR / "arc.sock"
COMMUNICATION_SOCKET = ARC_DIR / "communication.sock"
COMMUNICATION_DATABASE = ARC_DIR / "communication.sqlite3"
RESTART_ALWAYS = "always"
RESTART_ON_FAILURE = "on-failure"
RESTART_NEVER = "never"

HEALTH_ACTION_IGNORE = "ignore"
HEALTH_ACTION_RESTART = "restart"
HEALTH_ACTION_STOP = "stop"


class Pulse:
    def __init__(self, autofix: bool) -> None:
        self._autofix = autofix
        self._service_registry = ServiceRegistry()

        self._runtime = VirtualEnvManager()
        self._service_manager = ServiceManager(
            self._service_registry,
            runtime_python=self._runtime.python,
        )

        self._service_health_counter: defaultdict[int, int] = defaultdict(int)

        self._control_server: asyncio.AbstractServer | None = None
        self._communication_broker: CommunicationBroker | None = None
        self._previous_communication_socket = os.environ.get("ARC_COMMUNICATION_SOCKET")
        self._started_at = datetime.now(UTC)
        self._shutdown_event = asyncio.Event()
        self._shutdown_complete = False

    async def startup(
        self,
        wait_on_deps: bool = WAIT_ON_DEPENDENCIES,
    ) -> None:
        RuntimeBootstrap(self._runtime).ensure(self._autofix)
        tree = ConfigLoader(self._autofix).run()
        self._service_registry.register_tree(tree)

        await self._start_control_server()
        try:
            await self._start_communication_broker()
            await self._service_manager.start_all(wait_on_deps)
        except BaseException:
            await self.shutdown()
            raise

    async def _start_communication_broker(self) -> None:
        broker = CommunicationBroker(
            socket_path=COMMUNICATION_SOCKET,
            database_path=COMMUNICATION_DATABASE,
        )
        await broker.start()
        self._communication_broker = broker
        # ServiceProcess uses os.execve(..., os.environ.copy()), so every service
        # runner inherits the broker path without changing Pulse's control IPC.
        os.environ["ARC_COMMUNICATION_SOCKET"] = str(COMMUNICATION_SOCKET)

    async def _start_control_server(self) -> None:
        CONTROL_SOCKET.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        if CONTROL_SOCKET.exists():
            CONTROL_SOCKET.unlink()
        self._control_server = await asyncio.start_unix_server(
            self._handle_control_client,
            path=str(CONTROL_SOCKET),
        )

        os.chmod(CONTROL_SOCKET, 0o600)

        logger.info(
            "Pulse control socket listening at %s",
            CONTROL_SOCKET,
        )

    async def _handle_control_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            data = await reader.readline()
            if not data:
                return

            request = json.loads(data)
            command = request.get("command")

            if command == "status":
                response = await self._status_response()
            elif command == "logs":
                await self._stream_logs(reader, writer, request)
                return
            elif command == "start_service":
                response = await self._start_service(str(request.get("service", "")))
            elif command == "stop_service":
                response = await self._stop_service(str(request.get("service", "")))
            elif command == "restart_service":
                response = await self._restart_service(str(request.get("service", "")))
            elif command == "shutdown":
                response = {
                    "ok": True,
                    "message": "Shutdown requested",
                }
                writer.write((json.dumps(response) + "\n").encode())
                await writer.drain()
                # Let the main boot coroutine leave supervise(); its finally
                # block performs the single orderly shutdown and releases the
                # process-wide boot lock.
                self._shutdown_event.set()
                return
            else:
                response = {
                    "ok": False,
                    "error": f"Unknown command: {command}",
                }

            writer.write((json.dumps(response) + "\n").encode())
            await writer.drain()

        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # A local CLI may exit while Pulse is still preparing its reply.
            # This is a normal client disconnect, not a control-server failure.
            logger.debug("Control client disconnected before response delivery")
        except Exception as exc:
            logger.exception("Control request failed")
            response = {
                "ok": False,
                "error": str(exc),
            }
            try:
                writer.write((json.dumps(response) + "\n").encode())
                await writer.drain()
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
            ):
                pass

        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    async def _stream_logs(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        request: dict[str, object],
    ) -> None:
        """Stream journal-style log records over the local control socket."""
        from arc.cli.logs import (
            LogRecord,
            _LEVELS,
            _log_paths,
            _parse_header,
            _record_matches,
            _tail,
            parse_since,
        )

        service_value = request.get("service")
        service = str(service_value) if service_value else None
        level_value = request.get("level")
        level = str(level_value).upper() if level_value else None
        if level is not None and level not in _LEVELS:
            writer.write((json.dumps({"ok": False, "error": "Invalid log level."}) + "\n").encode())
            await writer.drain()
            return
        try:
            count = max(0, min(1000, int(request.get("lines", 50))))
            since = parse_since(str(request["since"])) if request.get("since") else None
        except (TypeError, ValueError) as exc:
            writer.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())
            await writer.drain()
            return

        paths = _log_paths(service)
        records = _tail(paths, count, level, since, service=service)
        writer.write(
            (json.dumps({"ok": True, "type": "begin", "files": len(paths)}) + "\n").encode()
        )
        for path, record in records:
            writer.write(
                (
                    json.dumps({
                        "ok": True,
                        "type": "record",
                        "source": path.stem,
                        "level": record.level,
                        "lines": record.lines,
                    }, ensure_ascii=False) + "\n"
                ).encode("utf-8")
            )
        follow = bool(request.get("follow", False))
        writer.write(
            (json.dumps({"ok": True, "type": "ready" if follow else "end", "files": len(paths)}) + "\n").encode()
        )
        await writer.drain()
        if not follow:
            return

        # A separate read task detects when the CLI closes the subscription.
        disconnect_task = asyncio.create_task(reader.read(1))
        cursors: dict[str, dict[str, object]] = {}
        try:
            for path in paths:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                cursors[str(path)] = {
                    "inode": stat.st_ino,
                    "offset": stat.st_size,
                    "pending": b"",
                    "accepted": True,
                    "level": "INFO",
                }

            while not disconnect_task.done():
                current_paths = _log_paths(service)
                for path in current_paths:
                    key = str(path)
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    cursor = cursors.get(key)
                    if cursor is None or cursor["inode"] != stat.st_ino or stat.st_size < int(cursor["offset"]):
                        cursor = {
                            "inode": stat.st_ino,
                            "offset": 0,
                            "pending": b"",
                            "accepted": True,
                            "level": "INFO",
                        }
                        cursors[key] = cursor
                    try:
                        with path.open("rb") as file:
                            file.seek(int(cursor["offset"]))
                            chunk = file.read()
                            cursor["offset"] = file.tell()
                    except OSError:
                        continue
                    if not chunk:
                        continue
                    data = bytes(cursor["pending"]) + chunk
                    complete = data.splitlines(keepends=True)
                    cursor["pending"] = b""
                    if complete and not complete[-1].endswith((b"\n", b"\r")):
                        cursor["pending"] = complete.pop()
                    shared_file = path.name == "arc.log" and path.parent.name == "workspace"
                    for raw in complete:
                        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                        header = _parse_header(line)
                        if header is not None:
                            timestamp, record_level, logger_name = header
                            cursor["level"] = record_level
                            cursor["accepted"] = _record_matches(
                                LogRecord(timestamp, record_level, logger_name, [line]),
                                level=level,
                                since=since,
                                service=service,
                                shared_file=shared_file,
                            )
                        if cursor["accepted"]:
                            writer.write(
                                (
                                    json.dumps({
                                        "ok": True,
                                        "type": "line",
                                        "source": path.stem,
                                        "level": cursor["level"],
                                        "line": line,
                                    }, ensure_ascii=False) + "\n"
                                ).encode("utf-8")
                            )
                await writer.drain()
                try:
                    await asyncio.wait_for(asyncio.shield(disconnect_task), timeout=0.25)
                except TimeoutError:
                    pass
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            if not disconnect_task.done():
                disconnect_task.cancel()
                try:
                    await disconnect_task
                except asyncio.CancelledError:
                    pass

    def _running_dependants(self, service_id: str) -> list[str]:
        return [
            item.config.name
            for item in self._service_registry.iter_startup_order()
            if service_id in item.config.depends_on
            and item.process is not None
            and item.process.is_alive()
        ]

    async def _start_service(self, service_id: str) -> dict[str, object]:
        if not service_id:
            return {"ok": False, "error": "A service ID is required."}
        try:
            target = self._service_registry.get(service_id)
        except KeyError:
            return {"ok": False, "error": f"Unknown ARC service: {service_id}"}

        # Start stopped dependencies first, following the same topological order
        # used by normal Core startup. Do not start unrelated services.
        dependencies: set[str] = set()

        def collect_dependencies(service) -> None:
            for dependency_id in service.config.depends_on:
                if dependency_id in dependencies:
                    continue
                dependency = self._service_registry.get(dependency_id)
                collect_dependencies(dependency)
                dependencies.add(dependency_id)

        try:
            collect_dependencies(target)
        except KeyError as exc:
            return {"ok": False, "error": str(exc)}

        startup_ids = dependencies | {service_id}
        started_dependencies: list[str] = []
        ordered = [
            service
            for service in self._service_registry.iter_startup_order()
            if service.config.name in startup_ids
        ]
        for service in ordered:
            if service.process is not None and not service.process.is_alive():
                self._service_manager.check(service)
            if service.process is not None and service.process.is_alive():
                continue

            try:
                await self._service_manager.start(service)
                await self._service_manager.wait_ready(service)
            except Exception:
                service.last_error = service.last_error or "Manual startup failed."
                raise

            if service.config.name != service_id:
                started_dependencies.append(service.config.name)

        return {
            "ok": True,
            "service": service_id,
            "state": target.state.value,
            "pid": target.pid,
            "started_dependencies": started_dependencies,
        }

    async def _restart_service(self, service_id: str) -> dict[str, object]:
        if not service_id:
            return {"ok": False, "error": "A service ID is required."}
        try:
            service = self._service_registry.get(service_id)
        except KeyError:
            return {"ok": False, "error": f"Unknown ARC service: {service_id}"}

        dependants = self._running_dependants(service_id)
        if dependants:
            return {
                "ok": False,
                "error": (
                    f"Cannot restart '{service_id}' while dependent services are running: "
                    + ", ".join(sorted(dependants))
                ),
            }

        if service.process is not None and not service.process.is_alive():
            self._service_manager.check(service)
        await self._service_manager.restart(service)
        logger.info("Service '%s' was restarted through the control socket", service_id)
        return {
            "ok": True,
            "service": service_id,
            "state": service.state.value,
            "pid": service.pid,
        }

    async def _stop_service(self, service_id: str) -> dict[str, object]:
        if not service_id:
            return {"ok": False, "error": "A service ID is required."}
        try:
            service = self._service_registry.get(service_id)
        except KeyError:
            return {"ok": False, "error": f"Unknown ARC service: {service_id}"}

        dependants = self._running_dependants(service_id)
        if dependants:
            return {
                "ok": False,
                "error": (
                    f"Cannot stop '{service_id}' while dependent services are running: "
                    + ", ".join(sorted(dependants))
                ),
            }

        await self._service_manager.stop(service)
        logger.info("Service '%s' was stopped through the control socket", service_id)
        return {"ok": True, "service": service_id, "state": service.state.value}

    async def _status_response(self) -> dict[str, object]:
        async def service_status(service) -> dict[str, object]:
            process = service.process
            running = process is not None and process.is_alive()
            report = await process.status(timeout=0.75) if running and process is not None else None
            started_at = service.started_at
            uptime = (
                max(0.0, (datetime.now(UTC) - started_at).total_seconds())
                if started_at is not None and running
                else 0.0
            )
            return {
                "id": service.config.name,
                "version": (
                    service.config.version
                    or (
                        self._runtime.installed_version(service.config.package)
                        if service.config.package else None
                    )
                    or "unknown"
                ),
                "state": service.state.value,
                "pid": service.pid,
                "running": running,
                "started_at": started_at.isoformat() if started_at is not None else None,
                "uptime_s": round(uptime, 1),
                "ready": report.ready if report is not None else None,
                "ready_reason": report.ready_reason if report is not None else None,
                "healthy": report.healthy if report is not None else None,
                "healthy_reason": report.healthy_reason if report is not None else None,
                "restart_count": service.restart_count,
                "last_error": service.last_error,
                "depends_on": list(service.config.depends_on),
                "restart_policy": service.config.restart,
                "health_policy": service.config.health,
            }

        services = await asyncio.gather(
            *(service_status(service) for service in self._service_registry.iter_startup_order())
        )
        return {
            "ok": True,
            "server": {
                "pid": os.getpid(),
                "started_at": self._started_at.isoformat(),
                "uptime_s": round(max(0.0, (datetime.now(UTC) - self._started_at).total_seconds()), 1),
                "state": "running" if not self._shutdown_event.is_set() else "stopping",
            },
            "services": services,
        }

    async def supervise(
        self,
        poll_interval: float = 2.0,
    ) -> None:
        while not self._shutdown_event.is_set():
            for service in self._service_registry.iter_startup_order():
                if service.state not in (
                    ServiceState.RUNNING,
                    ServiceState.FAILED,
                ):
                    continue

                outcome = self._service_manager.check(service)
                if outcome is not None:
                    logger.info(
                        "Service '%s' exited: %s",
                        service.config.name,
                        outcome.value,
                    )
                    if service.pid is not None:
                        self._service_health_counter.pop(service.pid, None)
                    if self._should_restart(service.config.restart, outcome):
                        await self._service_manager.restart(service)
                    continue

                process = service.process
                if process is None or service.pid is None:
                    continue

                status: ServiceStatus | None = await process.status()
                if status is None:
                    logger.warning(
                        "Could not determine health for service '%s'",
                        service.config.name,
                    )
                    continue

                pid = service.pid
                if status.healthy:
                    self._service_health_counter[pid] = 0
                    continue

                self._service_health_counter[pid] += 1
                if self._service_health_counter[pid] < MAX_UNHEALTHY_SERVICE_CHECKS:
                    continue

                self._service_health_counter[pid] = 0
                logger.warning(
                    "Service '%s' reports unhealthy: %s",
                    service.config.name,
                    status.healthy_reason,
                )

                if service.config.health == HEALTH_ACTION_RESTART:
                    await self._service_manager.restart(service)
                elif service.config.health == HEALTH_ACTION_STOP:
                    await self._service_manager.stop(service)

            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=poll_interval)
            except TimeoutError:
                pass

    @staticmethod
    def _should_restart(
        policy: str,
        outcome: ProcessOutcome,
    ) -> bool:
        if policy == RESTART_ALWAYS:
            return True
        if policy == RESTART_ON_FAILURE:
            return outcome is ProcessOutcome.CRASHED
        return False

    async def shutdown(self) -> None:
        if self._shutdown_complete:
            return
        self._shutdown_event.set()
        # Stop producers/consumers before closing their broker. Unacknowledged
        # events remain persisted and are retried after the next Pulse startup.
        await self._service_manager.stop_all()

        if self._communication_broker is not None:
            await self._communication_broker.close()
            self._communication_broker = None

        if self._control_server is not None:
            self._control_server.close()
            await self._control_server.wait_closed()
            self._control_server = None

        if CONTROL_SOCKET.exists():
            CONTROL_SOCKET.unlink(missing_ok=True)

        if self._previous_communication_socket is None:
            os.environ.pop("ARC_COMMUNICATION_SOCKET", None)
        else:
            os.environ["ARC_COMMUNICATION_SOCKET"] = self._previous_communication_socket
        self._shutdown_complete = True
