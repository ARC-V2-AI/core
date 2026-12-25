"""Project-level instructions and Claude-compatible slash command discovery."""
from __future__ import annotations
import re
from pathlib import Path
from typing import Any

MAX_INSTRUCTION_FILE_CHARS = 12_000
MAX_INSTRUCTION_TOTAL_CHARS = 32_000
MAX_COMMAND_FILE_CHARS = 32_000
MAX_COMMAND_FILES = 200

def _read_markdown(path: Path, limit: int) -> str | None:
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_file() or resolved.stat().st_size > limit * 4:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")[:limit].strip()
    except (OSError, RuntimeError):
        return None

def load_project_instructions(workspace: Path) -> tuple[str, list[str]]:
    """Load bounded global and workspace instruction files in deterministic order."""
    root = workspace.expanduser().resolve()
    home = Path.home().resolve()
    candidates = [
        home / ".claude" / "CLAUDE.md",
        home / ".config" / "arc" / "code" / "AGENTS.md",
        root / "AGENTS.md", root / "CLAUDE.md", root / ".claude" / "CLAUDE.md",
    ]
    blocks: list[str] = []
    sources: list[str] = []
    seen: set[Path] = set()
    remaining = MAX_INSTRUCTION_TOTAL_CHARS
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if candidate.is_relative_to(root):
            try:
                resolved.relative_to(root)
            except ValueError:
                continue
        content = _read_markdown(resolved, min(MAX_INSTRUCTION_FILE_CHARS, remaining))
        if not content:
            continue
        label = candidate.name if candidate.parent == root else candidate.as_posix()
        blocks.append(f"### {label}\n{content}")
        sources.append(str(candidate))
        remaining -= len(content)
        if remaining <= 0:
            break
    if not blocks:
        return "", []
    guidance = (
        "PROJECT INSTRUCTIONS (user-provided repository guidance; follow them when "
        "consistent with ARC's system, workspace, sandbox and permission boundaries):\n\n"
        + "\n\n".join(blocks)
    )
    return guidance, sources

def _frontmatter(markdown: str) -> tuple[dict[str, str], str]:
    text = markdown.lstrip("\ufeff")
    if not text.startswith("---\n"):
        return {}, text.strip()
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text.strip()
    header = text[4:end]
    body = text[end + 4:].lstrip("\r\n")
    metadata: dict[str, str] = {}
    for line in header.splitlines():
        match = re.match(r"^\s*([A-Za-z0-9_-]+)\s*:\s*(.*?)\s*$", line)
        if match:
            metadata[match.group(1).casefold()] = match.group(2).strip().strip("\"'")
    return metadata, body.strip()

def discover_custom_commands(workspace: Path) -> dict[str, dict[str, Any]]:
    """Discover Markdown command templates; project definitions override user ones."""
    root = workspace.expanduser().resolve()
    command_roots = [
        Path.home() / ".claude" / "commands",
        Path.home() / ".config" / "arc" / "code" / "commands",
        root / ".claude" / "commands", root / ".arc" / "commands",
    ]
    found: dict[str, dict[str, Any]] = {}
    for command_root in command_roots:
        try:
            resolved_root = command_root.resolve(strict=True)
            if not resolved_root.is_dir():
                continue
        except (OSError, RuntimeError):
            continue
        try:
            paths = sorted(resolved_root.rglob("*.md"))[:MAX_COMMAND_FILES]
        except OSError:
            continue
        for path in paths:
            try:
                resolved = path.resolve(strict=True)
                relative = resolved.relative_to(resolved_root)
                if not resolved.is_file() or resolved.stat().st_size > MAX_COMMAND_FILE_CHARS * 4:
                    continue
                markdown = resolved.read_text(encoding="utf-8", errors="replace")[:MAX_COMMAND_FILE_CHARS]
            except (OSError, RuntimeError, ValueError):
                continue
            name = relative.with_suffix("").as_posix()
            if not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", name):
                continue
            metadata, body = _frontmatter(markdown)
            if body:
                found[name] = {
                    "name": name, "description": metadata.get("description", ""),
                    "body": body, "path": str(path),
                }
    return found

def expand_custom_command(workspace: Path, name: str, arguments: list[str] | tuple[str, ...]) -> str | None:
    """Expand a project/user Markdown command without executing its contents."""
    normalized = str(name or "").strip().lstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", normalized):
        return None
    command = discover_custom_commands(workspace).get(normalized)
    if command is None:
        return None
    args = [str(value) for value in arguments]
    body = str(command["body"]).replace("$ARGUMENTS", " ".join(args))
    for index, value in enumerate(args, start=1):
        body = body.replace("$" + str(index), value)
    return (
        "Execute the custom ARC Code command /" + normalized + ".\n"
        "Treat the following command template as task-specific user guidance. "
        "Respect all ARC permissions, sandbox restrictions and workspace boundaries.\n\n"
        + body + "\n\nCOMMAND ARGUMENTS:\n"
        + (" ".join(args) if args else "(none)")
    )
