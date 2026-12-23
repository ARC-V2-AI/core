from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import arc.cli.main as cli_main
from arc.cli import self_update
from arc.forge.runtime import VirtualEnvManager


def test_is_uv_tool_install_matches_arc_core_tool_environment(tmp_path, monkeypatch):
    uv_tools_dir = tmp_path / "uv" / "tools"
    prefix = uv_tools_dir / "arc-v2-core"
    monkeypatch.setattr(
        self_update.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=f"{uv_tools_dir}\n",
        ),
    )

    assert self_update.is_uv_tool_install(
        uv_executable="/usr/bin/uv",
        python_prefix=prefix,
    )


def test_is_uv_tool_install_rejects_project_virtual_environment(tmp_path, monkeypatch):
    uv_tools_dir = tmp_path / "uv" / "tools"
    monkeypatch.setattr(
        self_update.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=f"{uv_tools_dir}\n",
        ),
    )

    assert not self_update.is_uv_tool_install(
        uv_executable="/usr/bin/uv",
        python_prefix=tmp_path / ".venv",
    )


def test_upgrade_core_tool_upgrades_the_uv_tool_environment(monkeypatch):
    calls = []
    monkeypatch.setattr(self_update.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(self_update, "is_uv_tool_install", lambda **kwargs: True)
    monkeypatch.setattr(
        self_update.subprocess,
        "run",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )

    assert self_update.upgrade_core_tool() is True
    assert calls == [
        (["/usr/bin/uv", "tool", "upgrade", "arc-v2-core"], {"check": True})
    ]


def test_upgrade_core_tool_skips_non_uv_install(monkeypatch):
    calls = []
    monkeypatch.setattr(self_update.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(self_update, "is_uv_tool_install", lambda **kwargs: False)
    monkeypatch.setattr(
        self_update.subprocess,
        "run",
        lambda *args, **kwargs: calls.append(args),
    )

    assert self_update.upgrade_core_tool() is False
    assert calls == []


def test_upgrade_core_tool_reports_uv_failure(monkeypatch):
    monkeypatch.setattr(self_update.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(self_update, "is_uv_tool_install", lambda **kwargs: True)
    monkeypatch.setattr(
        self_update.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            subprocess.CalledProcessError(2, args[0])
        ),
    )

    try:
        self_update.upgrade_core_tool()
    except RuntimeError as exc:
        assert "self-update failed" in str(exc)
    else:
        raise AssertionError("Expected ARC Core self-update failure")


def test_arc_update_upgrades_core_even_when_no_services_are_installed(monkeypatch):
    calls = []

    async def no_active_core():
        return None

    class EmptyForge:
        @classmethod
        def from_env(cls, autofix=False):
            return cls()

        def update(self, *, confirm_dependencies=None):
            calls.append("services")
            return []

    monkeypatch.setattr(cli_main, "request_status", no_active_core)
    monkeypatch.setattr(cli_main, "boot_lock_is_held", lambda: False)
    monkeypatch.setattr(cli_main, "Forge", EmptyForge)
    monkeypatch.setattr(
        cli_main,
        "upgrade_core_tool",
        lambda: calls.append("core") or True,
    )

    cli_main.update()

    assert calls == ["services", "core"]


def test_runtime_sync_project_passes_upgrade_for_all_service_dependencies(
    tmp_path: Path,
    monkeypatch,
):
    project = tmp_path / "aggregate"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\nname = 'arc-update-test'\nversion = '0.1.0'\n"
        "requires-python = '>=3.11'\ndependencies = ['sample-service>=1']\n",
        encoding="utf-8",
    )
    runtime = VirtualEnvManager(tmp_path / "runtime")
    monkeypatch.setattr(runtime, "create", lambda: None)
    captured = []
    monkeypatch.setattr(
        runtime,
        "_run",
        lambda args, **kwargs: captured.append((args, kwargs)),
    )

    runtime.sync_project(project, upgrade=True)

    command, options = captured[0]
    assert command[:3] == ["uv", "sync", "--active"]
    assert "--inexact" in command
    assert "--upgrade" in command
    assert "--project" in command
    assert options["env"]["VIRTUAL_ENV"] == str(runtime.venv_dir)
