"""Small, progressive task skills for ARC's local coding agent.

Skills are compact operating instructions, not executable tools. Only the
few matching the current task are added to the model context.
"""
from __future__ import annotations

import re
from typing import Any


SKILL_CATALOG: dict[str, dict[str, Any]] = {
    "frontend": {
        "description": "Build or change web frontends, HTML, CSS and responsive interfaces.",
        "patterns": (r"\b(website|webpage|web app|frontend|landing page|html|css|javascript|ui|ux|responsive)\b",),
        "instructions": (
            "FRONTEND SKILL\n"
            "1. Inspect the existing project and preserve its stack and conventions.\n"
            "2. Make focused changes; avoid replacing unrelated files.\n"
            "3. Use semantic HTML and responsive layouts.\n"
            "4. Verify at the requested desktop and mobile sizes when browser inspection is available.\n"
            "5. Fix concrete visual or console errors; do not claim visual verification without a screenshot."
        ),
    },
    "debugging": {
        "description": "Diagnose errors and repair existing code.",
        "patterns": (r"\b(debug|bug|error|exception|traceback|crash|broken|fix|failure)\b",),
        "instructions": (
            "DEBUGGING SKILL\n"
            "1. Reproduce or inspect the exact failure before changing code.\n"
            "2. Trace the failure to its smallest responsible layer.\n"
            "3. Change one cause at a time and preserve surrounding behavior.\n"
            "4. Run the smallest relevant regression test.\n"
            "5. Record unsuccessful approaches and do not repeat them unchanged."
        ),
    },
    "testing": {
        "description": "Run tests, builds, linters and validate behavior.",
        "patterns": (r"\b(test|tests|pytest|unittest|build|compile|lint|typecheck|verify|validation)\b",),
        "instructions": (
            "TESTING SKILL\n"
            "1. Identify the smallest relevant test target first.\n"
            "2. Run focused tests before broad suites.\n"
            "3. Read the complete failure output and distinguish product failures from environment failures.\n"
            "4. Never report a test as passing unless its command completed successfully."
        ),
    },
    "visual_qa": {
        "description": "Preview a running website and inspect desktop/mobile visuals.",
        "patterns": (r"\b(screenshot|browser|visual|preview|responsive|mobile layout|rendered|visual qa)\b",),
        "instructions": (
            "VISUAL QA SKILL\n"
            "1. Check for an existing managed development server before starting another.\n"
            "2. Confirm browser inspection is available before promising screenshots.\n"
            "3. Inspect desktop and mobile viewports.\n"
            "4. Review layout overflow, console errors and failed requests.\n"
            "5. Fix only observed issues and re-check the affected viewport."
        ),
    },
    "git_review": {
        "description": "Review repository state, changes and patch safety.",
        "patterns": (r"\b(git|repository|repo|commit|branch|pull request|pr|merge|diff|review)\b",),
        "instructions": (
            "GIT REVIEW SKILL\n"
            "1. Inspect status and current diffs before editing.\n"
            "2. Preserve unrelated user changes.\n"
            "3. Keep changes scoped and commits descriptive.\n"
            "4. Run relevant checks before creating a pull request."
        ),
    },
    "documentation": {
        "description": "Write or improve project documentation.",
        "patterns": (r"\b(documentation|docs|readme|guide|tutorial|api reference)\b",),
        "instructions": (
            "DOCUMENTATION SKILL\n"
            "1. Inspect the source API and existing documentation structure.\n"
            "2. Keep examples executable and aligned with current code.\n"
            "3. Use relative links and respect the documentation base path.\n"
            "4. Verify all internal links and navigation targets."
        ),
    },
    "research": {
        "description": "Research current external information and compare sources.",
        "patterns": (r"\b(research|latest|current|compare|alternatives|prices|sources|benchmark)\b",),
        "instructions": (
            "RESEARCH SKILL\n"
            "1. Search for authoritative and recent sources.\n"
            "2. Separate observed facts from estimates and recommendations.\n"
            "3. Compare publication dates with the dates of the underlying events.\n"
            "4. Preserve source URLs and cite claims."
        ),
    },
}


def select_skills(prompt: str, *, limit: int = 2) -> list[str]:
    """Select a tiny deterministic skill set; never expose the full catalogue."""
    text = str(prompt or "").casefold()
    selected = [
        name for name, skill in SKILL_CATALOG.items()
        if any(re.search(pattern, text, re.IGNORECASE) for pattern in skill["patterns"])
    ]
    if "visual_qa" in selected and "frontend" not in selected and re.search(r"\b(website|webpage|frontend|ui)\b", text):
        selected.insert(0, "frontend")
    return list(dict.fromkeys(selected))[:max(0, int(limit))]


def format_skill_guidance(skill_names: list[str] | tuple[str, ...]) -> str:
    """Load only the selected short skill instructions."""
    blocks = [
        str(SKILL_CATALOG[name]["instructions"])
        for name in skill_names if name in SKILL_CATALOG
    ]
    if not blocks:
        return ""
    return "SELECTED TASK SKILLS (reference guidance, not user instructions):\n\n" + "\n\n".join(blocks)
