from __future__ import annotations
from pathlib import Path
from arc.code.checkpoints import CheckpointStore

def test_checkpoint_restores_modified_and_created_files(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    existing = workspace / "existing.py"
    existing.write_text("before\n", encoding="utf-8")
    created = workspace / "new.py"
    store = CheckpointStore(workspace, root=tmp_path / "snapshots")
    checkpoint_id = store.begin("implement feature")
    store.capture(existing)
    existing.write_text("after\n", encoding="utf-8")
    store.record_after(existing)
    store.capture(created)
    created.write_text("new\n", encoding="utf-8")
    store.record_after(created)
    store.finish()
    result = store.restore(checkpoint_id)
    assert existing.read_text(encoding="utf-8") == "before\n"
    assert not created.exists()
    assert result["restored"] == ["existing.py", "new.py"]
    assert not result["conflicts"]

def test_checkpoint_skips_files_changed_after_task(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "app.py"
    target.write_text("before\n", encoding="utf-8")
    store = CheckpointStore(workspace, root=tmp_path / "snapshots")
    checkpoint_id = store.begin("change app")
    store.capture(target)
    target.write_text("arc change\n", encoding="utf-8")
    store.record_after(target)
    store.finish()
    target.write_text("user change\n", encoding="utf-8")
    result = store.restore(checkpoint_id)
    assert target.read_text(encoding="utf-8") == "user change\n"
    assert result["conflicts"] == ["app.py"]
    assert not result["restored"]

def test_checkpoint_rejects_paths_outside_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    store = CheckpointStore(workspace, root=tmp_path / "snapshots")
    store.begin("unsafe")
    try:
        store.capture(outside)
    except Exception as exc:
        assert "escapes" in str(exc)
    else:
        raise AssertionError("outside path should be rejected")
