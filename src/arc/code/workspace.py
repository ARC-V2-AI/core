from __future__ import annotations

import difflib
import os
import tempfile
from pathlib import Path

IGNORED_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", "dist", "build",
}
TEXT_SUFFIXES = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".rs", ".go", ".c", ".h", ".hpp", ".cpp", ".cc", ".java", ".kt",
    ".cs", ".rb", ".php", ".swift", ".sh", ".bash", ".zsh", ".fish",
    ".toml", ".yaml", ".yml", ".json", ".jsonl", ".xml", ".html", ".css",
    ".sql", ".md", ".markdown", ".rst", ".txt", ".csv", ".tsv", ".ini",
    ".cfg", ".conf", ".lock", ".graphql", ".proto", ".lua", ".pl", ".r", ".ipynb",
}
DOCUMENT_SUFFIXES = {
    ".pdf", ".doc", ".docx", ".odt", ".rtf", ".ppt", ".pptx", ".odp",
    ".xls", ".xlsx", ".ods", ".epub", ".png", ".jpg", ".jpeg", ".gif",
    ".webp", ".bmp", ".tif", ".tiff", ".mp3", ".wav", ".flac", ".ogg",
    ".m4a", ".aac", ".opus", ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
}
SENSITIVE_FILENAMES = {
    ".env", ".npmrc", ".pypirc", "credentials", "credentials.json",
    "id_rsa", "id_ed25519", "id_ecdsa", "known_hosts", "authorized_keys",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore"}


def resolve_workspace_path(workspace: Path, raw_path: str) -> Path:
    """Resolve a tool path and reject traversal or symlinks outside the workspace."""
    if not raw_path or "\x00" in raw_path:
        raise ValueError("A non-empty, valid workspace-relative path is required")
    root = workspace.expanduser().resolve()
    supplied_text = str(raw_path).strip()
    # Agent-visible shell commands run inside bubblewrap, where the host
    # workspace is mounted at /workspace. Accept that guest path in file APIs
    # too, then resolve it against the real host workspace root.
    if supplied_text == "/workspace":
        supplied_text = "."
    elif supplied_text.startswith("/workspace/"):
        supplied_text = supplied_text[len("/workspace/"):]
    supplied = Path(supplied_text).expanduser()
    if supplied.is_absolute():
        absolute = supplied.resolve(strict=False)
        try:
            supplied = absolute.relative_to(root)
        except ValueError as exc:
            raise ValueError("Path escapes the selected workspace") from exc
    candidate = (root / supplied).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("Path escapes the selected workspace") from exc
    return candidate


def is_sensitive_path(path: Path) -> bool:
    """Detect common credentials, private keys and secret files."""
    for part in path.parts:
        name = part.casefold()
        if name in SENSITIVE_FILENAMES or name.endswith(".pem") or name.endswith(".key"):
            return True
        if name.startswith(".env.") and name != ".env.example":
            return True
    return path.suffix.casefold() in SENSITIVE_SUFFIXES


def unified_file_diff(path: str, previous: str | None, updated: str) -> str:
    """Return a readable unified diff for a pending create or overwrite."""
    before = previous.splitlines(keepends=True) if previous is not None else []
    after = updated.splitlines(keepends=True)
    return "".join(difflib.unified_diff(
        before, after,
        fromfile=f"a/{path}" if previous is not None else "/dev/null",
        tofile=f"b/{path}",
    ))


def atomic_write_text(target: Path, content: str) -> None:
    """Atomically replace a UTF-8 workspace file after its caller gets approval."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target = target.parent.resolve() / target.name
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        mode = (target.stat().st_mode & 0o777) if target.exists() else 0o644
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
