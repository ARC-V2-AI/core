"""Validated, declarative UI payloads for ARC Code's read-only Plan mode."""

from __future__ import annotations

import math
from typing import Any


MAX_PLAN_UI_BLOCKS = 8
MAX_TABLE_ROWS = 20
MAX_CHART_ITEMS = 12


def normalize_plan_ui_spec(value: dict[str, Any]) -> dict[str, Any]:
    """Validate bounded Plan-mode UI data; never accept executable UI source."""
    if not isinstance(value, dict):
        raise ValueError("Plan UI expects an object")
    title = str(value.get("title") or "Plan overview").strip()[:120]
    description = str(value.get("description") or "").strip()[:500]
    raw_blocks = value.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks or len(raw_blocks) > MAX_PLAN_UI_BLOCKS:
        raise ValueError(f"Plan UI requires one to {MAX_PLAN_UI_BLOCKS} blocks")

    normalized: list[dict[str, Any]] = []
    for index, block in enumerate(raw_blocks):
        if not isinstance(block, dict):
            raise ValueError(f"Plan UI block {index + 1} must be an object")
        kind = str(block.get("type") or "note")
        heading = str(block.get("title") or "").strip()[:120]
        if kind == "note":
            content = str(block.get("content") or "").strip()[:2_000]
            if not content:
                raise ValueError(f"Plan UI note {index + 1} must contain text")
            normalized.append({"type": kind, "title": heading, "content": content})
        elif kind == "table":
            columns = block.get("columns")
            rows = block.get("rows")
            if not isinstance(columns, list) or not 2 <= len(columns) <= 6:
                raise ValueError("Plan UI tables require two to six columns")
            if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_TABLE_ROWS:
                raise ValueError(f"Plan UI tables require one to {MAX_TABLE_ROWS} rows")
            clean_columns = [str(column).strip()[:80] for column in columns]
            if any(not column for column in clean_columns):
                raise ValueError("Plan UI table column names cannot be empty")
            clean_rows: list[list[str]] = []
            for row in rows:
                if not isinstance(row, (list, tuple)) or len(row) != len(clean_columns):
                    raise ValueError("Every Plan UI table row must match the column count")
                clean_rows.append([str(cell)[:240] for cell in row])
            normalized.append({
                "type": kind, "title": heading, "columns": clean_columns, "rows": clean_rows,
            })
        elif kind == "bar_chart":
            items = block.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= MAX_CHART_ITEMS:
                raise ValueError(f"Plan UI charts require one to {MAX_CHART_ITEMS} items")
            clean_items = []
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("Plan UI chart items must be objects")
                label = str(item.get("label") or "").strip()[:80]
                try:
                    number = float(item.get("value"))
                except (TypeError, ValueError):
                    raise ValueError("Plan UI chart values must be numeric") from None
                if not label or not math.isfinite(number):
                    raise ValueError("Plan UI chart labels and values must be valid")
                clean_items.append({"label": label, "value": number})
            normalized.append({"type": kind, "title": heading, "items": clean_items})
        elif kind == "checklist":
            items = block.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 16:
                raise ValueError("Plan UI checklists require one to sixteen items")
            clean_items = []
            for item in items:
                if isinstance(item, dict):
                    label = str(item.get("label") or "").strip()[:180]
                    checked = bool(item.get("checked", False))
                else:
                    label, checked = str(item).strip()[:180], False
                if not label:
                    raise ValueError("Plan UI checklist items cannot be empty")
                clean_items.append({"label": label, "checked": checked})
            normalized.append({"type": kind, "title": heading, "items": clean_items})
        elif kind == "diagram":
            content = str(block.get("content") or "").strip()[:3_000]
            if not content:
                raise ValueError("Plan UI diagrams must contain text")
            normalized.append({"type": kind, "title": heading, "content": content})
        else:
            raise ValueError(
                f"Unsupported Plan UI block type: {kind}. "
                "Supported types: note, table, bar_chart, checklist, diagram."
            )

    return {"title": title or "Plan overview", "description": description, "blocks": normalized}
