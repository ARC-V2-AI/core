from __future__ import annotations

import asyncio
import json as json_module
import sys
from pathlib import Path
from typing import Annotated
from importlib.metadata import version as package_version

import cyclopts
from cyclopts import Parameter
from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.table import Table

from arc.theme import ARC_CORE_RICH_THEME

from arc.boot.boot import main as boot
from arc.cli.control import boot_lock_is_held, request_control, wait_for_shutdown
from arc.cli.logs import show_logs
from arc.cli.status import request_status
from arc.cli.self_update import upgrade_core_tool
from arc.forge.types import ServiceSpec
from arc.forge.forge import (
    DependencyInstallationDeclinedError,
    Forge,
    ForgeError,
    ServiceAlreadyInstalledError,
    ServiceNotFoundError,
)

app = cyclopts.App(version=package_version("arc-v2-core"))
console = Console(theme=ARC_CORE_RICH_THEME)


def _emit_json(payload: object) -> None:
    """Write one machine-readable JSON value to stdout without terminal styling."""
    sys.stdout.write(json_module.dumps(payload, ensure_ascii=False) + "\n")


def _handle_cli_error(exc: Exception, *, debug: bool) -> None:
    if debug:
        console.print_exception()
        return

    if isinstance(exc, ServiceAlreadyInstalledError):
        console.print(f"[red]Error:[/red] {exc}")
        return

    if isinstance(exc, ServiceNotFoundError):
        console.print(f"[red]Error:[/red] {exc}")
        return

    if isinstance(exc, ForgeError):
        console.print(f"[red]Forge error:[/red] {exc}")
        return

    if isinstance(exc, FileNotFoundError):
        console.print(f"[red]Error:[/red] {exc}")
        return

    if isinstance(exc, PermissionError):
        console.print(f"[red]Permission error:[/red] {exc}")
        return

    console.print(f"[red]Error:[/red] {exc}")


def _run(command) -> None:
    try:
        command()
    except Exception as exc:
        _handle_cli_error(exc, debug=False)
        raise SystemExit(1) from None


@app.default
async def start(
    *,
    autofix: bool = False,
    debug: bool = False,
) -> None:
    try:
        await boot(
            autofix=autofix,
        )
    except Exception as exc:
        _handle_cli_error(
            exc,
            debug=debug,
        )
        raise SystemExit(1) from None


def _confirm_dependency_installation(services: list[ServiceSpec]) -> bool:
    """Ask before Forge installs missing transitive ARC services."""
    table = Table(title="Missing ARC Service Dependencies", header_style="bold")
    table.add_column("Service", no_wrap=True)
    table.add_column("Name")
    table.add_column("Version", no_wrap=True)
    table.add_column("Depends on")

    for spec in services:
        table.add_row(
            spec.id,
            spec.name,
            spec.version,
            ", ".join(spec.depends) or "—",
        )

    console.print(table)
    if not sys.stdin.isatty():
        console.print(
            "[yellow]Cannot ask for dependency confirmation without an interactive terminal. "
            "Run the install command from a terminal to approve the dependency tree.[/yellow]"
        )
        return False
    return Confirm.ask("Install these ARC service dependencies automatically?", default=False)


@app.command
def install(
    source: str,
    *,
    autofix: bool = False,
    debug: bool = False,
) -> None:
    console.print()
    console.print("[bold cyan]ARC-V2[/bold cyan] [dim]· FORGE[/dim]")
    console.print("[dim]────────────────────────────────────────────────────[/dim]")
    console.print("[bold]Installing service[/bold]")
    console.print(f"[cyan]{source}[/cyan]")
    console.print(
        "[dim]Installation time depends on the package. Packages with native "
        "dependencies may need to compile and can take several minutes.[/dim]"
    )
    console.print("[dim]Please keep this terminal open until installation finishes.[/dim]")
    console.print()

    try:
        forge = Forge.from_env(
            autofix=autofix,
        )

        spec = forge.install(
            source,
            confirm_dependencies=_confirm_dependency_installation,
        )

    except KeyboardInterrupt:
        console.print("[yellow]Installation interrupted by user.[/yellow]")
        raise SystemExit(130) from None
    except DependencyInstallationDeclinedError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        return
    except Exception as exc:
        _handle_cli_error(
            exc,
            debug=debug,
        )
        raise SystemExit(1) from None

    console.print(
        f"[bold green]✓ Installed[/bold green] '{spec.id}' "
        f"[dim]({spec.version})[/dim]"
    )


@app.command
def update(
    *,
    autofix: bool = False,
    debug: bool = False,
) -> None:
    try:
        active = asyncio.run(request_status())
    except (FileNotFoundError, ConnectionError, OSError, TimeoutError):
        active = None
    if boot_lock_is_held() or (isinstance(active, dict) and active.get("ok")):
        console.print(
            "[yellow]ARC Core is running. Stop it before updating so service processes "
            "cannot keep using code that was already imported. Run `arc stop`, then "
            "`arc update`, then start ARC again with `arc` or `arc code`.[/yellow]"
        )
        raise SystemExit(1)

    console.print()
    console.print("[bold cyan]ARC-V2[/bold cyan] [dim]· FORGE[/dim]")
    console.print("[dim]────────────────────────────────────────────────────[/dim]")
    console.print("[bold]Updating ARC services, dependencies and Core[/bold]")
    console.print(
        "[dim]Forge resolves all installed services together and upgrades their "
        "declared Python dependencies in one operation, using the Service Runner "
        "version required by the updated Core.[/dim]"
    )
    console.print()

    try:
        forge = Forge.from_env(autofix=autofix)
        core_updated = upgrade_core_tool()
        updates = forge.update(
            confirm_dependencies=_confirm_dependency_installation,
        )
    except KeyboardInterrupt:
        console.print("[yellow]Update interrupted by user.[/yellow]")
        raise SystemExit(130) from None
    except DependencyInstallationDeclinedError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        return
    except Exception as exc:
        _handle_cli_error(exc, debug=debug)
        raise SystemExit(1) from None

    if updates:
        table = Table(title="Updated ARC Services", header_style="bold")
        table.add_column("Service", no_wrap=True)
        table.add_column("Previous", no_wrap=True)
        table.add_column("Current", no_wrap=True)

        for service_id, previous, current in updates:
            table.add_row(service_id, previous, current)

        console.print(table)
    else:
        console.print("[dim]No ARC services are installed.[/dim]")

    if core_updated:
        console.print(
            "[bold green]✓ ARC Core and its Python dependencies updated[/bold green]"
        )
        console.print(
            "[yellow]Restart ARC to load the updated Core: run "
            "`arc` or `arc code`.[/yellow]"
        )
    else:
        console.print(
            "[dim]Skipped ARC Core self-update: this installation is not managed "
            "by uv tool (for example, a development checkout).[/dim]"
        )

    console.print("[bold green]✓ ARC update completed[/bold green]")


@app.command
def remove(
    service_id: str,
    *,
    autofix: bool = False,
    debug: bool = False,
) -> None:
    try:
        forge = Forge.from_env(
            autofix=autofix,
        )

        forge.remove(service_id)

    except Exception as exc:
        _handle_cli_error(
            exc,
            debug=debug,
        )
        raise SystemExit(1) from None

    console.print(f"[green]Removed[/green] '{service_id}'")


@app.command(name="list")
def list_services(
    *,
    native: bool = False,
    autofix: bool = False,
    debug: bool = False,
    json: bool = False,
) -> None:
    """List installed services, or the official ARC service catalog."""
    try:
        forge = Forge.from_env(autofix=autofix)
        if native:
            _list_native_services(forge, debug=debug, json_output=json)
            return

        services = forge.list()

    except Exception as exc:
        if json:
            _emit_json({"ok": False, "error": str(exc)})
        else:
            _handle_cli_error(
                exc,
                debug=debug,
            )
        raise SystemExit(1) from None

    if json:
        _emit_json({
            "ok": True,
            "services": [spec.model_dump(mode="json") for spec in services],
        })
        return

    if not services:
        console.print("[dim]No ARC services installed.[/dim]")
        return

    table = Table(
        title="Installed ARC Services",
        header_style="bold",
    )

    table.add_column("ID", no_wrap=True)
    table.add_column("Version", no_wrap=True)
    table.add_column("Package", no_wrap=True)
    table.add_column("Module", no_wrap=True)

    for spec in services:
        table.add_row(
            spec.id,
            spec.version,
            spec.package,
            spec.module,
        )

    console.print(table)


def _list_native_services(
    forge: Forge,
    *,
    debug: bool,
    json_output: bool = False,
) -> None:
    """Display official services and optionally install selected entries."""
    native_services = forge.list_native()
    if json_output:
        _emit_json({
            "ok": True,
            "services": [
                {
                    "id": service_id,
                    "repository": repository,
                    "installed": installed_spec is not None,
                    "version": installed_spec.version if installed_spec is not None else None,
                    "service": (
                        installed_spec.model_dump(mode="json")
                        if installed_spec is not None
                        else None
                    ),
                }
                for service_id, repository, installed_spec in native_services
            ],
        })
        return

    if not native_services:
        console.print("[dim]No official ARC services are currently published.[/dim]")
        return

    table = Table(
        title="Official ARC Services",
        header_style="bold",
    )
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Service", no_wrap=True)
    table.add_column("Version", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Repository", overflow="fold")

    available: list[tuple[str, str]] = []
    for service_id, repository, installed_spec in native_services:
        if installed_spec is None:
            selection = str(len(available) + 1)
            version_text = "—"
            status = "[yellow]○ Available[/yellow]"
            available.append((service_id, repository))
        else:
            selection = "—"
            version_text = installed_spec.version
            status = "[green]✓ Installed[/green]"

        table.add_row(selection, service_id, version_text, status, repository)

    console.print(table)

    if not available:
        console.print("[dim]All official ARC services are already installed.[/dim]")
        return

    if not sys.stdin.isatty():
        console.print(
            "[dim]Install an available service with "
            "`arc install <service-id>`.[/dim]"
        )
        return

    console.print(
        "[dim]Select one or more available services by number, separated by commas. "
        "Enter 'q' to cancel.[/dim]"
    )
    selection = Prompt.ask("Install", console=console, default="q").strip().lower()
    if selection in {"", "q", "quit", "cancel"}:
        return

    selected_indices: list[int] = []
    try:
        for value in selection.split(","):
            index = int(value.strip())
            if index < 1 or index > len(available):
                raise ValueError
            if index not in selected_indices:
                selected_indices.append(index)
    except ValueError:
        console.print(
            f"[red]Invalid selection.[/red] Choose numbers from 1 to {len(available)}, "
            "separated by commas, or enter 'q' to cancel."
        )
        return

    for index in selected_indices:
        service_id, _repository = available[index - 1]
        console.print()
        console.print(f"[bold]Installing {service_id}[/bold]")
        try:
            spec = forge.install(
                service_id,
                confirm_dependencies=_confirm_dependency_installation,
            )
        except KeyboardInterrupt:
            console.print("[yellow]Installation interrupted by user.[/yellow]")
            raise SystemExit(130) from None
        except DependencyInstallationDeclinedError as exc:
            console.print(f"[yellow]{exc}[/yellow]")
            return
        except Exception as exc:
            _handle_cli_error(exc, debug=debug)
            console.print(f"[red]Could not install {service_id}.[/red]")
            continue

        console.print(
            f"[bold green]✓ Installed[/bold green] '{spec.id}' "
            f"[dim]({spec.version})[/dim]"
        )


@app.command
def info(
    service_id: str,
    *,
    debug: bool = False,
    json: bool = False,
) -> None:
    try:
        forge = Forge.from_env()
        spec = forge.info(service_id)

    except Exception as exc:
        if json:
            _emit_json({"ok": False, "error": str(exc)})
        else:
            _handle_cli_error(
                exc,
                debug=debug,
            )
        raise SystemExit(1) from None

    if json:
        _emit_json({"ok": True, "service": spec.model_dump(mode="json")})
        return

    table = Table.grid(
        padding=(0, 2),
    )

    table.add_column(
        style="bold",
        no_wrap=True,
    )
    table.add_column()

    table.add_row(
        "ID",
        spec.id,
    )
    table.add_row(
        "Name",
        spec.name,
    )
    table.add_row(
        "Version",
        spec.version,
    )
    table.add_row(
        "Package",
        spec.package,
    )
    table.add_row(
        "Module",
        spec.module,
    )
    table.add_row(
        "Description",
        spec.description or "—",
    )
    table.add_row(
        "Restart",
        spec.restart,
    )
    table.add_row(
        "Health",
        spec.health,
    )
    table.add_row(
        "Depends",
        ", ".join(spec.depends) or "none",
    )

    console.print(f"[bold]Service: {spec.id}[/bold]")
    console.print(table)


def _format_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    value = max(0, int(seconds))
    days, remainder = divmod(value, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, secs = divmod(remainder, 60)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


@app.command
def stop(
    service: str | None = None,
    *,
    timeout: float = 30.0,
) -> None:
    """Stop one ARC service, or stop Pulse and all managed services."""
    if service:
        try:
            response = asyncio.run(request_control("stop_service", service=service))
        except (FileNotFoundError, ConnectionError, OSError, TimeoutError) as exc:
            console.print(f"[red]Could not contact ARC Pulse:[/red] {exc}")
            raise SystemExit(1) from None
        if not response.get("ok"):
            console.print(f"[red]Could not stop service:[/red] {response.get('error', 'unknown error')}")
            raise SystemExit(1)
        console.print(f"[green]✓ Stopped service[/green] '{service}'")
        return

    try:
        response = asyncio.run(request_control("shutdown"))
    except (FileNotFoundError, ConnectionError, OSError, TimeoutError) as exc:
        if not boot_lock_is_held():
            console.print("[yellow]ARC Core is not running.[/yellow]")
            return
        console.print(
            "[red]ARC Core is running, but its control socket is unavailable.[/red] "
            f"{exc}"
        )
        raise SystemExit(1) from None

    if not response.get("ok"):
        console.print(f"[red]Could not stop ARC Core:[/red] {response.get('error', 'unknown error')}")
        raise SystemExit(1)

    console.print("[dim]Shutdown requested. Waiting for services and Pulse to exit…[/dim]")
    if not wait_for_shutdown(timeout):
        console.print(
            f"[red]ARC Core did not release its boot lock within {timeout:g} seconds.[/red] "
            "Inspect `arc logs --level ERROR` before using a forced process kill."
        )
        raise SystemExit(1)
    console.print("[green]✓ ARC Core stopped[/green]")


@app.command
def logs(
    *,
    follow: Annotated[bool, Parameter(alias="-f")] = False,
    lines: Annotated[int, Parameter(alias="-n")] = 50,
    service: str | None = None,
    level: str | None = None,
    since: str | None = None,
    json: bool = False,
) -> None:
    """Show recent ARC logs, or follow new log entries like journalctl -f."""
    try:
        show_logs(
            lines=lines,
            follow=follow,
            service=service,
            level=level,
            since=since,
            json_output=json,
        )
    except ValueError as exc:
        if json:
            _emit_json({"ok": False, "error": str(exc)})
        else:
            console.print(f"[red]Invalid log options:[/red] {exc}")
        raise SystemExit(2) from None


@app.command
def status(*, json: bool = False) -> None:
    try:
        response = asyncio.run(request_status())
    except FileNotFoundError:
        if json:
            _emit_json({
                "ok": True,
                "running": False,
                "version": package_version("arc-v2-core"),
                "server": None,
                "services": [],
            })
        else:
            console.print("[yellow]ARC is not running.[/yellow]")
        return
    except (ConnectionRefusedError, ConnectionResetError, OSError, TimeoutError) as exc:
        if not boot_lock_is_held():
            if json:
                _emit_json({
                    "ok": True,
                    "running": False,
                    "version": package_version("arc-v2-core"),
                    "server": None,
                    "services": [],
                })
            else:
                console.print("[yellow]ARC is not running.[/yellow]")
            return
        if json:
            _emit_json({"ok": False, "error": f"Could not connect to ARC: {exc}"})
        else:
            console.print(f"[red]Could not connect to ARC:[/red] {exc}")
        raise SystemExit(1) from None

    if not response.get("ok"):
        if json:
            _emit_json(response)
        else:
            console.print(f"[red]Error:[/red] {response.get('error', 'unknown error')}")
        raise SystemExit(1)

    if json:
        payload = dict(response)
        payload["running"] = bool(response.get("server"))
        payload["version"] = package_version("arc-v2-core")
        _emit_json(payload)
        return

    server = response.get("server") or {}
    if server:
        console.print(
            f"[bold cyan]ARC Core[/bold cyan] [dim]v{package_version('arc-v2-core')}[/dim] "
            f"[green]{server.get('state', 'running').upper()}[/green]  "
            f"[dim]PID {server.get('pid', '—')} · Uptime {_format_duration(server.get('uptime_s'))}[/dim]"
        )
        if server.get("started_at"):
            console.print(f"[dim]Started: {server['started_at']}[/dim]")

    services = response.get("services", [])
    if not services:
        console.print("[dim]No services registered.[/dim]")
        return

    table = Table(title="ARC Services", header_style="bold")
    table.add_column("ID", no_wrap=True)
    table.add_column("Version", no_wrap=True)
    table.add_column("State", no_wrap=True)
    table.add_column("Ready", no_wrap=True)
    table.add_column("Health", no_wrap=True)
    table.add_column("PID", no_wrap=True)
    table.add_column("Uptime", no_wrap=True)
    table.add_column("Restarts", no_wrap=True)

    for service in services:
        ready = service.get("ready")
        healthy = service.get("healthy")
        ready_text = "yes" if ready is True else ("no" if ready is False else "—")
        health_text = "healthy" if healthy is True else ("unhealthy" if healthy is False else "—")
        table.add_row(
            str(service.get("id", "unknown")),
            str(service.get("version") or "unknown"),
            str(service.get("state", "unknown")),
            ready_text,
            health_text,
            str(service.get("pid") or "—"),
            _format_duration(service.get("uptime_s")),
            str(service.get("restart_count", 0)),
        )

    console.print(table)
    for service in services:
        reason = service.get("last_error") or service.get("healthy_reason") or service.get("ready_reason")
        if reason:
            console.print(f"[yellow]{service.get('id', 'unknown')}:[/yellow] {reason}")


@app.command
def code(
    workspace: Path = Path.cwd(),
    *,
    yes: bool = False,
) -> None:
    """Launch the ARC Code terminal coding agent in a workspace."""
    from arc.code.cli import run

    run(workspace, yes=yes)


if __name__ == "__main__":
    app()
