from __future__ import annotations

from pathlib import Path

from arc.code.skills import discover_custom_skills, format_skill_guidance, select_skills


def test_custom_skill_is_discovered_and_selected(tmp_path: Path) -> None:
    skill_dir = tmp_path / ".claude" / "skills" / "database-migrations"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: database-migrations\ndescription: SQLite schema migrations and database upgrades\n---\n"
        "1. Inspect the current schema.\n2. Add a reversible migration.\n",
        encoding="utf-8",
    )
    discovered = discover_custom_skills(tmp_path)
    assert [item["name"] for item in discovered] == ["database-migrations"]
    selected = select_skills("Plan a SQLite schema migration", workspace=tmp_path)
    assert "custom:database-migrations" in selected
    guidance = format_skill_guidance(selected, workspace=tmp_path)
    assert "Add a reversible migration" in guidance
