"""Self-update helpers for ARC Core installations managed by uv tools."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

CORE_PACKAGE = "arc-v2-core"


def is_uv_tool_install(
    *,
    uv_executable: str | None = None,
    python_prefix: str | Path | None = None,
) -> bool:
    """Return whether this CLI is running inside uv's environment for ARC Core.

    Development checkouts and installations managed by other package managers
    are deliberately left untouched.
    """
    executable = uv_executable or shutil.which("uv")
    if executable is None:
        return False

    try:
        result = subprocess.run(
            [executable, "tool", "dir"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False

    if result.returncode != 0 or not result.stdout.strip():
        return False

    tool_environment = (
        Path(result.stdout.strip()).expanduser().resolve() / CORE_PACKAGE
    )
    active_prefix = Path(python_prefix or sys.prefix).expanduser().resolve()

    try:
        active_prefix.relative_to(tool_environment)
    except ValueError:
        return False

    return True


def upgrade_core_tool() -> bool:
    """Upgrade ARC Core and all packages in its uv tool environment.

    Returns True when a uv-managed ARC Core installation was upgraded and
    False when this command is running from a development or non-uv install.
    """
    uv_executable = shutil.which("uv")
    if uv_executable is None or not is_uv_tool_install(
        uv_executable=uv_executable,
    ):
        return False

    try:
        subprocess.run(
            [uv_executable, "tool", "upgrade", CORE_PACKAGE],
            check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("uv was not found while updating ARC Core.") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"ARC Core self-update failed (uv exited with status {exc.returncode})."
        ) from exc

    return True
