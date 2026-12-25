from __future__ import annotations
from pathlib import Path
from arc.code.project_config import discover_custom_commands, expand_custom_command, load_project_instructions

def test_project_instructions_are_loaded_in_workspace(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Use pytest.", encoding="utf-8")
    guidance, sources = load_project_instructions(tmp_path)
    assert "Use pytest." in guidance
    assert any(source.endswith("AGENTS.md") for source in sources)

def test_custom_command_expands_arguments(tmp_path: Path) -> None:
    commands = tmp_path / ".claude" / "commands"
    commands.mkdir(parents=True)
    (commands / "review.md").write_text(
        "---\ndescription: Review code\n---\nReview $ARGUMENTS and inspect $1.",
        encoding="utf-8",
    )
    found = discover_custom_commands(tmp_path)
    assert "review" in found
    expanded = expand_custom_command(tmp_path, "review", ["src/main.py", "carefully"])
    assert expanded is not None
    assert "src/main.py carefully" in expanded
    assert "src/main.py" in expanded

def test_command_rejects_traversal(tmp_path: Path) -> None:
    assert expand_custom_command(tmp_path, "../secret", []) is None
