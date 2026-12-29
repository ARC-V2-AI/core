"""Forge visual tokens shared by ARC Core's native interfaces.

This module is intentionally not used by ARC Code. The coding-agent terminal
frontend owns its own presentation and remains independently themeable.
"""

from rich.theme import Theme


FORGE_DARK = {
    "canvas": "#141311",
    "surface": "#1D1A16",
    "surface_raised": "#25211C",
    "surface_hover": "#302A23",
    "border": "#383129",
    "border_strong": "#514538",
    "text": "#F2E9DC",
    "text_secondary": "#B9AA98",
    "text_muted": "#A09283",
    "accent": "#D99A66",
    "accent_hover": "#E5AD7F",
    "success": "#A7C6A7",
    "warning": "#E3C17B",
    "error": "#E4A096",
    "info": "#9DBBD0",
}

ARC_CORE_RICH_THEME = Theme(
    {
        "cyan": FORGE_DARK["accent"],
        "bold cyan": f"bold {FORGE_DARK['accent_hover']}",
        "green": FORGE_DARK["success"],
        "bold green": f"bold {FORGE_DARK['success']}",
        "yellow": FORGE_DARK["warning"],
        "bold yellow": f"bold {FORGE_DARK['warning']}",
        "red": FORGE_DARK["error"],
        "bold red": f"bold {FORGE_DARK['error']}",
        "blue": FORGE_DARK["info"],
        "dim": FORGE_DARK["text_muted"],
        "bold": f"bold {FORGE_DARK['text']}",
        "arc.brand": f"bold {FORGE_DARK['accent']}",
        "arc.text": FORGE_DARK["text"],
        "arc.secondary": FORGE_DARK["text_secondary"],
        "arc.muted": FORGE_DARK["text_muted"],
        "arc.info": FORGE_DARK["info"],
        "arc.success": FORGE_DARK["success"],
        "arc.warning": FORGE_DARK["warning"],
        "arc.error": FORGE_DARK["error"],
        "arc.table.header": f"bold {FORGE_DARK['text']}",
        "arc.log.debug": FORGE_DARK["text_muted"],
        "arc.log.info": FORGE_DARK["text_secondary"],
        "arc.log.warning": FORGE_DARK["warning"],
        "arc.log.error": FORGE_DARK["error"],
        "arc.log.critical": f"bold {FORGE_DARK['error']}",
    },
    inherit=True,
)


ARC_CORE_QT_STYLESHEET = f"""
QDialog, QMenu, QMessageBox {{
    background-color: {FORGE_DARK["canvas"]};
    color: {FORGE_DARK["text"]};
}}
QWidget {{
    color: {FORGE_DARK["text"]};
    font-size: 13px;
}}
QLabel {{
    color: {FORGE_DARK["text"]};
    background: transparent;
}}
QTableWidget {{
    background-color: {FORGE_DARK["surface"]};
    alternate-background-color: {FORGE_DARK["surface_raised"]};
    color: {FORGE_DARK["text"]};
    gridline-color: {FORGE_DARK["border"]};
    border: 1px solid {FORGE_DARK["border"]};
    selection-background-color: {FORGE_DARK["surface_hover"]};
    selection-color: {FORGE_DARK["text"]};
    outline: none;
}}
QTableWidget::item {{
    padding: 5px 8px;
    border: 0;
}}
QTableWidget::item:selected {{
    background-color: {FORGE_DARK["surface_hover"]};
}}
QHeaderView::section {{
    background-color: {FORGE_DARK["surface_raised"]};
    color: {FORGE_DARK["text_secondary"]};
    padding: 8px 10px;
    border: 0;
    border-bottom: 1px solid {FORGE_DARK["border_strong"]};
    font-weight: 600;
}}
QPushButton {{
    background-color: {FORGE_DARK["surface_raised"]};
    color: {FORGE_DARK["text"]};
    border: 1px solid {FORGE_DARK["border_strong"]};
    border-radius: 4px;
    padding: 7px 14px;
}}
QPushButton:hover {{
    border-color: {FORGE_DARK["accent"]};
    background-color: {FORGE_DARK["surface_hover"]};
}}
QPushButton:pressed {{
    background-color: {FORGE_DARK["surface"]};
}}
QPushButton:disabled {{
    color: {FORGE_DARK["text_muted"]};
    border-color: {FORGE_DARK["border"]};
}}
QPushButton:focus {{
    border: 1px solid {FORGE_DARK["accent"]};
}}
QMenu {{
    border: 1px solid {FORGE_DARK["border_strong"]};
    padding: 4px;
}}
QMenu::item {{
    padding: 7px 24px 7px 10px;
    border-radius: 3px;
}}
QMenu::item:selected {{
    background-color: {FORGE_DARK["surface_hover"]};
    color: {FORGE_DARK["accent_hover"]};
}}
QMenu::separator {{
    height: 1px;
    background: {FORGE_DARK["border"]};
    margin: 4px 6px;
}}
QScrollBar:vertical {{
    background: {FORGE_DARK["surface"]};
    width: 10px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {FORGE_DARK["border_strong"]};
    min-height: 24px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: {FORGE_DARK["text_muted"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    background: {FORGE_DARK["surface"]};
    height: 10px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: {FORGE_DARK["border_strong"]};
    min-width: 24px;
    border-radius: 4px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}
"""
