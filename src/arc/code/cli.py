from __future__ import annotations

from pathlib import Path

from arc.code.launcher import launch_code


def run(workspace: Path, *, yes: bool = False) -> None:
    """Start Core services when needed, then launch the interactive ARC Code UI."""
    launch_code(workspace, yes=yes)
