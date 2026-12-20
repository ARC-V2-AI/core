from __future__ import annotations

import shlex


# Work-only and no-prompt modes may run only simple, statically bounded commands.
# Arbitrary tests and Python scripts execute project code, so they require a human.
def unattended_command_policy(command: str) -> tuple[bool, str]:
    if not isinstance(command, str) or not command.strip():
        return False, "empty command"
    if len(command) > 1_000:
        return False, "command exceeds the unattended limit"
    if any(ord(character) < 32 or ord(character) == 127 for character in command):
        return False, "control characters and newlines are not allowed"
    forbidden = (";", "|", "&", ">", "<", "`", "$", "(", ")")
    if any(character in command for character in forbidden):
        return False, "shell operators, substitutions and compound commands are not allowed"

    try:
        parts = shlex.split(command, posix=True)
    except ValueError:
        return False, "command could not be parsed safely"
    if not parts:
        return False, "empty command"

    exact = {
        ("git", "status"),
        ("git", "status", "--short"),
        ("git", "status", "--short", "--branch"),
        ("git", "diff", "--stat"),
        ("git", "diff", "--name-only"),
        ("git", "branch", "--show-current"),
        ("git", "log", "--oneline"),
    }
    if tuple(parts) in exact:
        return True, "allowlisted read-only Git inspection"

    if len(parts) >= 4 and parts[:2] == ["ruff", "check"]:
        arguments = parts[2:]
        allowed_flags = {"--no-cache", "--quiet", "-q"}
        paths = [item for item in arguments if not item.startswith("-")]
        flags = [item for item in arguments if item.startswith("-")]
        safe_paths = all(
            item != ".."
            and not item.startswith("/")
            and ".." not in item.split("/")
            for item in paths
        )
        if (
            "--no-cache" in flags
            and paths
            and safe_paths
            and all(flag in allowed_flags for flag in flags)
        ):
            return True, "allowlisted Ruff static analysis with cache writes disabled"
        return False, "Ruff needs --no-cache and workspace-relative paths with non-mutating flags"

    return False, "command is not in the unattended allowlist"


__all__ = ["unattended_command_policy"]
