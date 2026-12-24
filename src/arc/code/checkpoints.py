"""Persistent, conflict-aware checkpoints for ARC-managed workspace file edits."""
from __future__ import annotations
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

class CheckpointError(RuntimeError):
    """A checkpoint could not safely capture or restore a workspace file."""

class CheckpointStore:
    """Snapshot original file bytes once per task and restore only unchanged outputs."""
    def __init__(self, workspace: Path, *, root: Path | None = None, max_file_bytes: int = 2_000_000) -> None:
        self.workspace = workspace.expanduser().resolve()
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        workspace_key = hashlib.sha256(os.fsencode(str(self.workspace))).hexdigest()[:20]
        self.root = (root or (data_home / "arc" / "code" / "checkpoints" / workspace_key)).expanduser()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.root.chmod(0o700)
        except OSError:
            pass
        self.max_file_bytes = max(1, int(max_file_bytes))
        self._lock = threading.RLock()
        self._active: dict[str, Any] | None = None

    @staticmethod
    def _digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def _relative(self, path: Path) -> tuple[Path, str]:
        target = path.expanduser().resolve(strict=False)
        try:
            relative = target.relative_to(self.workspace)
        except ValueError as exc:
            raise CheckpointError("Checkpoint path escapes the selected workspace") from exc
        return target, relative.as_posix()

    def begin(self, label: str) -> str:
        with self._lock:
            if self._active is not None:
                raise CheckpointError("A task checkpoint is already active")
            checkpoint_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
            folder = self.root / checkpoint_id
            folder.mkdir(mode=0o700)
            self._active = {
                "id": checkpoint_id, "label": str(label)[:240],
                "created_at": datetime.now(timezone.utc).isoformat(),
                "entries": {}, "folder": str(folder),
            }
            self._persist_active()
            return checkpoint_id

    def _manifest_path(self, checkpoint_id: str) -> Path:
        if not checkpoint_id or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789TtZz-_" for ch in checkpoint_id):
            raise CheckpointError("Invalid checkpoint identifier")
        return self.root / checkpoint_id / "manifest.json"

    def _persist_active(self) -> None:
        if self._active is None:
            return
        folder = Path(self._active["folder"])
        manifest = {key: value for key, value in self._active.items() if key != "folder"}
        target = folder / "manifest.json"
        temporary = folder / "manifest.json.tmp"
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        os.replace(temporary, target)

    def capture(self, path: Path) -> None:
        """Capture a file before its first ARC-managed modification in this task."""
        with self._lock:
            if self._active is None:
                return
            target, relative = self._relative(path)
            if relative in self._active["entries"]:
                return
            exists = target.is_file()
            if target.exists() and not exists:
                raise CheckpointError("The target exists but is not a regular file")
            backup_name: str | None = None
            before_hash: str | None = None
            mode: int | None = None
            if exists:
                data = target.read_bytes()
                if len(data) > self.max_file_bytes:
                    raise CheckpointError(
                        f"{relative} exceeds the {self.max_file_bytes:,}-byte checkpoint limit; refusing an untracked edit"
                    )
                backup_name = f"{len(self._active['entries']):04d}.bin"
                backup = Path(self._active["folder"]) / backup_name
                backup.write_bytes(data)
                try:
                    backup.chmod(0o600)
                except OSError:
                    pass
                before_hash = self._digest(data)
                mode = stat.S_IMODE(target.stat().st_mode)
            self._active["entries"][relative] = {
                "exists_before": exists, "backup": backup_name,
                "before_sha256": before_hash, "before_mode": mode,
                "after_sha256": None, "restored": False,
            }
            self._persist_active()

    def record_after(self, path: Path) -> None:
        """Record the post-edit digest used to detect later external changes."""
        with self._lock:
            if self._active is None:
                return
            target, relative = self._relative(path)
            entry = self._active["entries"].get(relative)
            if entry is None:
                raise CheckpointError("The file was not captured before modification")
            if target.is_file():
                data = target.read_bytes()
                if len(data) > self.max_file_bytes:
                    raise CheckpointError("Edited file exceeds the checkpoint size limit")
                entry["after_sha256"] = self._digest(data)
            else:
                entry["after_sha256"] = None
            self._persist_active()

    def finish(self) -> dict[str, Any] | None:
        with self._lock:
            active, self._active = self._active, None
            if active is None:
                return None
            if not active["entries"]:
                shutil.rmtree(active["folder"], ignore_errors=True)
                return None
            folder = Path(active["folder"])
            manifest = {key: value for key, value in active.items() if key != "folder"}
            target = folder / "manifest.json"
            temporary = folder / "manifest.json.tmp"
            temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            try:
                temporary.chmod(0o600)
            except OSError:
                pass
            os.replace(temporary, target)
            return self._summary(manifest)

    @staticmethod
    def _summary(manifest: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(manifest.get("id", "")), "label": str(manifest.get("label", "")),
            "created_at": str(manifest.get("created_at", "")),
            "files": sorted(str(path) for path in (manifest.get("entries") or {})),
            "restored": bool(manifest.get("restored_at")),
        }

    def list(self, limit: int = 10) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        try:
            folders = sorted(
                (path for path in self.root.iterdir() if path.is_dir()),
                key=lambda path: path.name, reverse=True,
            )
        except OSError:
            return summaries
        for folder in folders[:max(1, min(int(limit), 50))]:
            try:
                payload = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    summaries.append(self._summary(payload))
            except (OSError, json.JSONDecodeError):
                continue
        return summaries

    def latest(self) -> dict[str, Any] | None:
        for summary in self.list(limit=50):
            if not summary["restored"]:
                return summary
        return None

    def restore(self, checkpoint_id: str) -> dict[str, Any]:
        """Restore files only when their current bytes still match ARC's post-edit state."""
        with self._lock:
            manifest_path = self._manifest_path(checkpoint_id)
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CheckpointError("Checkpoint does not exist or is unreadable") from exc
            entries = manifest.get("entries")
            if not isinstance(entries, dict) or not entries:
                raise CheckpointError("Checkpoint contains no file snapshots")
            restored: list[str] = []
            conflicts: list[str] = []
            errors: list[str] = []
            folder = manifest_path.parent
            for relative, entry in entries.items():
                try:
                    target, _ = self._relative(self.workspace / relative)
                    if entry.get("restored"):
                        continue
                    expected = entry.get("after_sha256")
                    if expected is None:
                        conflicts.append(relative)
                        continue
                    current_hash = self._digest(target.read_bytes()) if target.is_file() else None
                    if current_hash != expected:
                        conflicts.append(relative)
                        continue
                    if entry.get("exists_before"):
                        backup_name = entry.get("backup")
                        if not backup_name:
                            raise CheckpointError("Missing backup data")
                        backup = (folder / backup_name).resolve(strict=True)
                        backup.relative_to(folder.resolve())
                        data = backup.read_bytes()
                        target.parent.mkdir(parents=True, exist_ok=True)
                        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.arc-rewind-", dir=target.parent)
                        try:
                            os.fchmod(descriptor, int(entry.get("before_mode") or 0o644))
                            with os.fdopen(descriptor, "wb") as handle:
                                handle.write(data)
                                handle.flush()
                                os.fsync(handle.fileno())
                            os.replace(temporary_name, target)
                        except BaseException:
                            try:
                                os.close(descriptor)
                            except OSError:
                                pass
                            Path(temporary_name).unlink(missing_ok=True)
                            raise
                    elif target.is_file():
                        target.unlink()
                    else:
                        raise CheckpointError("Created file is no longer present")
                    entry["restored"] = True
                    restored.append(relative)
                except (OSError, ValueError, CheckpointError) as exc:
                    errors.append(f"{relative}: {exc}")
            if not conflicts and not errors and all(item.get("restored") for item in entries.values()):
                manifest["restored_at"] = datetime.now(timezone.utc).isoformat()
            else:
                manifest.pop("restored_at", None)
                manifest["restore_attempted_at"] = datetime.now(timezone.utc).isoformat()
            manifest["restore_result"] = {
                "restored": restored, "conflicts": conflicts, "errors": errors,
            }
            temporary = manifest_path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            try:
                temporary.chmod(0o600)
            except OSError:
                pass
            os.replace(temporary, manifest_path)
            return {"id": checkpoint_id, "restored": restored, "conflicts": conflicts, "errors": errors}
