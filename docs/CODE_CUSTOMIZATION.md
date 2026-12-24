# ARC Code project customization

ARC Code reads a small set of project instruction files at the start of each task:

- AGENTS.md in the workspace root
- CLAUDE.md in the workspace root
- .claude/CLAUDE.md in the workspace
- User-level ~/.claude/CLAUDE.md and ~/.config/arc/code/AGENTS.md

The contents are bounded and are treated as project guidance. They do not override ARC's workspace restrictions, sandbox boundaries or permission prompts.

## Skills

Built-in task skills are selected automatically. Custom skills use the SKILL.md format and can live in:

- .claude/skills/<skill-name>/SKILL.md
- .agents/skills/<skill-name>/SKILL.md
- skills/<skill-name>/SKILL.md
- ~/.claude/skills/<skill-name>/SKILL.md
- ~/.agents/skills/<skill-name>/SKILL.md
- ~/.config/arc/code/skills/<skill-name>/SKILL.md

Optional YAML frontmatter:

~~~yaml
---
name: database-migrations
description: SQLite schema migrations and database upgrades
---
~~~

The Markdown body contains the task guidance. ARC discovers skills progressively and includes only the best-matching small set for a task. Use /skills to inspect available skills.

## Custom slash commands

Create Markdown files under .claude/commands/ or ~/.claude/commands/. Nested directories become slash-command namespaces.

Example .claude/commands/review.md:

~~~markdown
---
description: Review the current changes for correctness
---
Review the current changes. Inspect the relevant files and tests.
Focus on correctness, regressions and missing coverage.
Pay special attention to: $ARGUMENTS
~~~

Invoke it with /review security and error handling. $ARGUMENTS expands to the complete argument string and $1, $2, etc. expand individual arguments. Command files are prompt templates; ARC does not execute them as shell scripts. Use /commands to list discovered commands.

## Progress and waiting mini-game

ARC Code animates its status line while a task is active and displays elapsed time and task phase. Runtime queue, prefill, time-to-first-token and generation-speed metrics are displayed only when the Runtime actually emits them.

When no agent event has arrived for 18 seconds, ARC may offer a quick arithmetic game. Accept with y, dismiss with n, or stop an active game with q. Inference and tool execution continue independently. Disable the offer with:

~~~text
/settings waiting_game off
~~~

## File checkpoints and rewind

In Build and Auto modes, ARC automatically snapshots files before its own write_file and edit_file tools modify them. Checkpoints are stored in the user's ARC data directory, not in the repository.

- /checkpoints lists recent checkpoints.
- /rewind previews the latest unrestored checkpoint.
- Confirm with yes to restore or no to cancel.

Restoration compares each current file with the exact post-edit content recorded by ARC. Files changed outside ARC after the checkpoint are skipped and reported as conflicts rather than overwritten. Newly created files are removed only when they still match ARC's recorded output.

This first checkpoint implementation covers ARC-managed file editing tools. It does not roll back shell commands, package installation, running processes, external services or arbitrary edits made by other applications.
