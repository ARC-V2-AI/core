from __future__ import annotations

import asyncio
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.prompt import Confirm
from rich.table import Table

from arc.cli.status import request_status
from arc.forge.forge import (
    DependencyInstallationDeclinedError,
    Forge,
    ForgeError,
)
from arc.forge.types import ServiceSpec
from arc.foundation.constants import ARC_DIR, CONTROL_SOCKET

REQUIRED_SERVICES = ("inference-runtime", "memory")
BOOT_LOCK_PATH = ARC_DIR / ".pulse.lock"
CORE_LOG_PATH = ARC_DIR / "arc-code-core.log"
STARTUP_TIMEOUT_SECONDS = 300


class CodeStartupError(RuntimeError):
    """A required ARC Code service or Core startup step is unavailable."""


def missing_required_services(installed_ids: set[str] | list[str]) -> list[str]:
    installed = set(installed_ids)
    return [service_id for service_id in REQUIRED_SERVICES if service_id not in installed]


def _status() -> dict[str, Any] | None:
    try:
        response = asyncio.run(request_status())
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, OSError):
        return None
    if not isinstance(response, dict) or not response.get("ok"):
        return None
    return response


def _service_ids(status: dict[str, Any]) -> set[str]:
    return {
        str(item.get("id"))
        for item in status.get("services", [])
        if isinstance(item, dict) and item.get("id")
    }


def _boot_lock_is_held() -> bool:
    if not BOOT_LOCK_PATH.exists():
        return False
    try:
        descriptor = os.open(BOOT_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            return False
    finally:
        os.close(descriptor)


def _confirm_dependency_installation(services: list[ServiceSpec], *, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        return False
    table = Table(title="Additional ARC service dependencies", header_style="bold")
    table.add_column("Service", no_wrap=True)
    table.add_column("Name")
    table.add_column("Version", no_wrap=True)
    for spec in services:
        table.add_row(spec.id, spec.name, spec.version)
    Console().print(table)
    return Confirm.ask("Install these dependencies with ARC Forge?", default=False)


def _install_missing_services(console: Console, *, yes: bool) -> bool:
    forge = Forge.from_env()
    installed = {spec.id for spec in forge.list()}
    missing = missing_required_services(installed)
    if not missing:
        return False

    table = Table(title="ARC Code requires these services", header_style="bold")
    table.add_column("Service", no_wrap=True)
    table.add_column("Purpose")
    descriptions = {
        "inference-runtime": "Loads the model and provides inference, context inspection and file processing.",
        "memory": "Provides persistent identity and long-term memory for the Agent.",
    }
    for service_id in missing:
        table.add_row(service_id, descriptions[service_id])
    console.print(table)

    commands = "\n".join(f"  arc install {service_id}" for service_id in missing)
    if not yes and not sys.stdin.isatty():
        console.print("Install the missing services from an interactive terminal with:")
        console.print(commands)
        raise CodeStartupError("Required services are missing. Install them with the commands above, then retry arc code.")
    if not yes and not Confirm.ask("Install the missing services automatically with ARC Forge?", default=True):
        console.print("Install them manually with:")
        console.print(commands)
        raise CodeStartupError("ARC Code cannot start without the required services.")

    for service_id in missing:
        console.print(f"\n[bold cyan]Forge[/bold cyan] · installing [bold]{service_id}[/bold]")
        try:
            spec = forge.install(
                service_id,
                confirm_dependencies=lambda services: _confirm_dependency_installation(services, yes=yes),
            )
        except DependencyInstallationDeclinedError as exc:
            raise CodeStartupError(
                "Dependency installation was declined. Install the dependencies, then retry arc code."
            ) from exc
        except Exception as exc:
            raise CodeStartupError(f"Could not install '{service_id}': {exc}") from exc
        console.print(f"[green]Installed {spec.id} ({spec.version})[/green]")
    return True


async def _request_shutdown() -> None:
    reader, writer = await asyncio.open_unix_connection(str(CONTROL_SOCKET))
    try:
        writer.write((json.dumps({"command": "shutdown"}) + "\n").encode())
        await writer.drain()
        await reader.readline()
    finally:
        writer.close()
        await writer.wait_closed()


def _stop_core() -> None:
    try:
        asyncio.run(_request_shutdown())
    except OSError as exc:
        raise CodeStartupError(f"Could not request an ARC shutdown: {exc}") from exc
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _status() is None and not _boot_lock_is_held():
            return
        time.sleep(0.25)
    raise CodeStartupError("ARC did not shut down within 30 seconds; inspect arc status and the Core log.")


def _tail_log(limit: int = 35) -> str:
    try:
        return "\n".join(CORE_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:])
    except OSError:
        return ""


def _wait_for_core(process: subprocess.Popen[bytes] | None, *, timeout: int) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = _status()
        if current is not None:
            return current
        if process is not None and process.poll() is not None:
            details = _tail_log()
            raise CodeStartupError(
                "ARC Core exited before its control socket became ready."
                + (f"\n\nLast Core log lines:\n{details}" if details else "")
            )
        time.sleep(0.35)
    details = _tail_log()
    raise CodeStartupError(
        f"ARC Core did not become ready within {timeout} seconds."
        + (f"\n\nLast Core log lines:\n{details}" if details else "")
    )


def _start_core(console: Console, *, yes: bool) -> dict[str, Any]:
    ARC_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not yes and not Confirm.ask("ARC Core is not running. Start it in the background now?", default=True):
        raise CodeStartupError("Start ARC Core first with arc, then run arc code again.")
    descriptor = os.open(CORE_LOG_PATH, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "ab", buffering=0) as logfile:
            process = subprocess.Popen(
                [sys.executable, "-m", "arc.boot.boot"],
                stdin=subprocess.DEVNULL,
                stdout=logfile,
                stderr=subprocess.STDOUT,
                cwd=Path.cwd(),
                env={**os.environ, "PYTHONUNBUFFERED": "1", "LOG_CONSOLE": "false", "LOG_FILE": str(CORE_LOG_PATH)},
                start_new_session=True,
                close_fds=True,
            )
    except OSError as exc:
        raise CodeStartupError(f"Could not start ARC Core: {exc}") from exc
    console.print(f"[cyan]Starting ARC Core[/cyan] · PID {process.pid}")
    return _wait_for_core(process, timeout=STARTUP_TIMEOUT_SECONDS)


def _ensure_core(console: Console, *, yes: bool, installed_services_changed: bool) -> None:
    current = _status()
    if current is None and _boot_lock_is_held():
        console.print("[dim]ARC Core is starting in another process…[/dim]")
        current = _wait_for_core(None, timeout=45)

    if current is not None and installed_services_changed:
        console.print("[yellow]New services were installed while ARC Core was already running.[/yellow]")
        if not yes and not Confirm.ask(
            "Restart ARC Core now so Pulse can register the new services? This stops all ARC services.",
            default=False,
        ):
            raise CodeStartupError("Restart Core manually to load the new services, then run arc code again.")
        _stop_core()
        current = None

    if current is not None:
        missing = missing_required_services(_service_ids(current))
        if missing:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and missing:
                time.sleep(0.25)
                updated = _status()
                if updated is not None:
                    current = updated
                    missing = missing_required_services(_service_ids(current))
            if missing:
                console.print("[yellow]Pulse has not registered: " + ", ".join(missing) + "[/yellow]")
                if not yes and not Confirm.ask("Restart ARC Core so Pulse loads the installed services?", default=False):
                    raise CodeStartupError("Restart Core to register these services, then run arc code again.")
                _stop_core()
                current = None

    if current is None:
        _start_core(console, yes=yes)


def _wait_for_services(timeout: int = STARTUP_TIMEOUT_SECONDS) -> None:
    deadline = time.monotonic() + timeout
    states: dict[str, str] = {}
    while time.monotonic() < deadline:
        current = _status()
        if current is None:
            time.sleep(0.5)
            continue
        services = {
            str(item.get("id")): item
            for item in current.get("services", [])
            if isinstance(item, dict) and item.get("id")
        }
        states = {
            service_id: str(services.get(service_id, {}).get("state", "not registered"))
            for service_id in REQUIRED_SERVICES
        }
        failed = {name: state for name, state in states.items() if state.casefold() in {"failed", "stopped"}}
        if failed:
            raise CodeStartupError(
                "A required ARC service failed to start: "
                + ", ".join(f"{key}={value}" for key, value in failed.items())
                + f". Inspect arc status and {CORE_LOG_PATH}."
            )
        if all(state.casefold() == "running" for state in states.values()):
            break
        time.sleep(0.5)
    else:
        raise CodeStartupError(
            "Required services did not become ready in time: "
            + ", ".join(f"{key}={value}" for key, value in states.items())
        )

    _wait_for_http_endpoints(timeout=timeout)


def _probe_http_endpoints() -> None:
    """Check that both HTTP APIs respond, not merely that Pulse reports RUNNING."""
    from arc_v2_inference_client import InferenceClient

    with InferenceClient(timeout=5) as client:
        client.model.get()
        client.memory.health()


def _wait_for_http_endpoints(
    timeout: int = STARTUP_TIMEOUT_SECONDS,
    *,
    probe=None,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> None:
    """Wait for Runtime model and Memory health endpoints to become reachable."""
    check = probe or _probe_http_endpoints
    deadline = monotonic() + max(1, timeout)
    last_error: Exception | None = None
    while True:
        try:
            check()
            return
        except Exception as exc:
            last_error = exc
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(1.0, remaining))
    detail = f": {last_error}" if last_error is not None else ""
    raise CodeStartupError(
        f"Inference Runtime or ARC Memory did not become ready within {timeout} seconds{detail}. "
        f"Inspect arc status and {CORE_LOG_PATH}."
    ) from last_error


def launch_code(workspace: Path, *, yes: bool = False) -> None:
    console = Console()
    root = workspace.expanduser().resolve()
    try:
        if not root.exists() or not root.is_dir():
            raise CodeStartupError(f"Workspace does not exist or is not a directory: {root}")
        changed = _install_missing_services(console, yes=yes)
        _ensure_core(console, yes=yes, installed_services_changed=changed)
        _wait_for_services()
        from arc.code.terminal.app import run_app
        console.print(f"[bold cyan]ARC CODE[/bold cyan] · {root}")
        run_app(root, os.getenv("ARC_RUNTIME_URL", "http://127.0.0.1:7842"))
    except KeyboardInterrupt:
        console.print("[yellow]ARC Code startup cancelled.[/yellow]")
        raise SystemExit(130) from None
    except (CodeStartupError, ForgeError) as exc:
        console.print(f"[red]ARC Code:[/red] {exc}")
        raise SystemExit(1) from None
