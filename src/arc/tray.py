from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import subprocess
import sys
from typing import Any

from arc.theme import ARC_CORE_QT_STYLESHEET, FORGE_DARK

logger = logging.getLogger(__name__)


def _has_desktop_session() -> bool:
    """Return whether this process was started inside a graphical Linux session."""
    return sys.platform == "linux" and bool(
        os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
    )


def start_tray() -> subprocess.Popen[bytes] | None:
    """Start the optional Qt tray companion after Pulse has become available.

    Keeping the tray in its own process gives Qt ownership of the GUI main thread
    and prevents desktop integration from affecting the Pulse event loop.
    """
    if not _has_desktop_session():
        return None

    if importlib.util.find_spec("PySide6") is None:
        logger.info(
            "ARC system tray is not enabled. Install ARC Core with the 'tray' extra "
            "to enable it."
        )
        return None

    try:
        return subprocess.Popen(
            [sys.executable, "-m", "arc.tray", "--child"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except OSError:
        logger.warning("Could not start the ARC system tray process.", exc_info=True)
        return None


def stop_tray(process: subprocess.Popen[bytes] | None) -> None:
    """Stop the tray companion during orderly Pulse shutdown."""
    if process is None or process.poll() is not None:
        return

    try:
        process.terminate()
    except ProcessLookupError:
        return
    except OSError:
        logger.debug("Could not signal the ARC tray process.", exc_info=True)
        return

    try:
        process.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except ProcessLookupError:
            return
        except OSError:
            logger.debug("Could not kill the ARC tray process.", exc_info=True)
            return
        try:
            process.wait(timeout=2.0)
        except (subprocess.TimeoutExpired, OSError):
            logger.warning("The ARC tray process did not exit cleanly.")
    except OSError:
        logger.debug("Could not wait for the ARC tray process.", exc_info=True)


def _request_status() -> dict[str, Any] | None:
    from arc.cli.control import request_control

    try:
        return asyncio.run(request_control("status", timeout=2.0))
    except (FileNotFoundError, ConnectionError, OSError, TimeoutError, ValueError):
        return None


def _format_duration(seconds: object) -> str:
    if not isinstance(seconds, (float, int)):
        return "—"
    value = max(0, int(seconds))
    days, remainder = divmod(value, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, secs = divmod(remainder, 60)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _run_qt_tray() -> int:
    try:
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
        from PySide6.QtWidgets import (
            QAbstractItemView,
            QApplication,
            QDialog,
            QHBoxLayout,
            QHeaderView,
            QLabel,
            QMenu,
            QMessageBox,
            QPushButton,
            QSystemTrayIcon,
            QTableWidget,
            QTableWidgetItem,
            QVBoxLayout,
        )
    except ImportError:
        logger.info("PySide6 is not installed; ARC tray process will exit.")
        return 0

    def _status_color(value: object) -> QColor | None:
        normalized = str(value).strip().casefold()
        if normalized in {"running", "ready", "healthy", "yes", "active", "started"}:
            return QColor(FORGE_DARK["success"])
        if normalized in {"failed", "error", "unhealthy", "not ready", "no", "crashed"}:
            return QColor(FORGE_DARK["error"])
        if normalized in {"starting", "restarting", "stopping", "pending"}:
            return QColor(FORGE_DARK["warning"])
        return None

    class InspectorWindow(QDialog):
        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle("ARC Core · Inspector")
            self.setMinimumSize(780, 430)

            layout = QVBoxLayout(self)
            self.summary = QLabel("Connecting to ARC Core…")
            self.summary.setWordWrap(True)
            layout.addWidget(self.summary)

            self.table = QTableWidget(0, 8)
            self.table.setHorizontalHeaderLabels(
                ["Service", "Version", "State", "Ready", "Health", "PID", "Uptime", "Restarts"]
            )
            self.table.setAlternatingRowColors(True)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.ResizeToContents
            )
            self.table.horizontalHeader().setStretchLastSection(True)
            layout.addWidget(self.table)

            buttons = QHBoxLayout()
            buttons.addStretch(1)
            refresh_button = QPushButton("Refresh")
            close_button = QPushButton("Close")
            refresh_button.clicked.connect(self.refresh)
            close_button.clicked.connect(self.close)
            buttons.addWidget(refresh_button)
            buttons.addWidget(close_button)
            layout.addLayout(buttons)

            self._timer = QTimer(self)
            self._timer.setInterval(3000)
            self._timer.timeout.connect(self.refresh)
            self._timer.start()
            self.refresh()

        def refresh(self) -> None:
            response = _request_status()
            if not response or not response.get("ok"):
                self.summary.setText(
                    "ARC Core status is temporarily unavailable. The tray will close "
                    "when the server has stopped."
                )
                self.table.setRowCount(0)
                return

            server = response.get("server")
            if not isinstance(server, dict):
                self.summary.setText("ARC Core is not running.")
                self.table.setRowCount(0)
                return

            state = str(server.get("state", "running")).upper()
            self.summary.setText(
                f"ARC Core · {state} · PID {server.get('pid', '—')} · "
                f"Uptime {_format_duration(server.get('uptime_s'))}\n"
                f"Started: {server.get('started_at') or '—'}"
            )

            services = response.get("services")
            service_rows = services if isinstance(services, list) else []
            self.table.setRowCount(len(service_rows))

            for row, service in enumerate(service_rows):
                if not isinstance(service, dict):
                    continue
                ready = service.get("ready")
                healthy = service.get("healthy")
                values = [
                    service.get("id", "unknown"),
                    service.get("version") or "unknown",
                    service.get("state", "unknown"),
                    "Ready" if ready is True else ("Not ready" if ready is False else "—"),
                    "Healthy" if healthy is True else ("Unhealthy" if healthy is False else "—"),
                    service.get("pid") or "—",
                    _format_duration(service.get("uptime_s")),
                    service.get("restart_count", 0),
                ]
                reason = (
                    service.get("last_error")
                    or service.get("healthy_reason")
                    or service.get("ready_reason")
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if column in (2, 3, 4):
                        status_color = _status_color(value)
                        if status_color is not None:
                            item.setForeground(status_color)
                    if reason:
                        item.setToolTip(str(reason))
                    self.table.setItem(row, column, item)

        def closeEvent(self, event: Any) -> None:
            self._timer.stop()
            super().closeEvent(event)

    class TrayController:
        def __init__(self, app: QApplication) -> None:
            self.app = app
            self.inspector: InspectorWindow | None = None
            self._missed_status_checks = 0

            pixmap = QPixmap(64, 64)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(
                QPen(
                    QColor(FORGE_DARK["accent"]),
                    6,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(8, 7, 48, 50, 3, 3)
            painter.setPen(QPen(Qt.PenStyle.NoPen))
            painter.setBrush(QColor(FORGE_DARK["accent"]))
            painter.drawRect(24, 23, 16, 16)
            painter.setBrush(QColor(FORGE_DARK["success"]))
            painter.drawEllipse(43, 43, 12, 12)
            painter.end()

            self.icon = QSystemTrayIcon(QIcon(pixmap), app)
            self.menu = QMenu()
            self.status_action = QAction("ARC Core · Running", self.menu)
            self.status_action.setEnabled(False)
            self.menu.addAction(self.status_action)
            self.menu.addSeparator()

            inspect_action = self.menu.addAction("Inspect ARC Core")
            inspect_action.triggered.connect(self.show_inspector)

            self.stop_action = self.menu.addAction("Stop ARC Core")
            self.stop_action.triggered.connect(self.stop_core)

            self.icon.setContextMenu(self.menu)
            self.icon.activated.connect(self._on_activated)
            self.icon.setToolTip("ARC Core · Running")
            self.icon.show()

            self.timer = QTimer()
            self.timer.setInterval(2500)
            self.timer.timeout.connect(self.refresh_status)
            self.timer.start()
            self.refresh_status()

        def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
                self.show_inspector()

        def show_inspector(self) -> None:
            if self.inspector is None:
                self.inspector = InspectorWindow()
                self.inspector.destroyed.connect(self._clear_inspector)
            self.inspector._timer.start()
            self.inspector.show()
            self.inspector.raise_()
            self.inspector.activateWindow()

        def _clear_inspector(self) -> None:
            self.inspector = None

        def stop_core(self) -> None:
            answer = QMessageBox.question(
                self.inspector,
                "Stop ARC Core?",
                "This will gracefully stop Pulse and all managed services.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

            from arc.cli.control import request_control

            try:
                response = asyncio.run(request_control("shutdown", timeout=3.0))
            except (FileNotFoundError, ConnectionError, OSError, TimeoutError, ValueError) as exc:
                QMessageBox.warning(
                    self.inspector,
                    "ARC Core",
                    f"Could not contact ARC Pulse: {exc}",
                )
                return

            if not response.get("ok"):
                QMessageBox.warning(
                    self.inspector,
                    "ARC Core",
                    str(response.get("error", "Could not stop ARC Core.")),
                )
                return

            self.stop_action.setEnabled(False)
            self.status_action.setText("ARC Core · Stopping")
            self.icon.setToolTip("ARC Core · Stopping")

        def refresh_status(self) -> None:
            response = _request_status()
            if not response or not response.get("ok"):
                self._missed_status_checks += 1
                self.status_action.setText("ARC Core · Reconnecting…")
                if self._missed_status_checks >= 3:
                    self.timer.stop()
                    self.icon.hide()
                    self.app.quit()
                return

            server = response.get("server")
            if not isinstance(server, dict):
                self.timer.stop()
                self.icon.hide()
                self.app.quit()
                return

            self._missed_status_checks = 0
            state = str(server.get("state", "running")).title()
            pid = server.get("pid", "—")
            uptime = _format_duration(server.get("uptime_s"))
            self.status_action.setText(f"ARC Core · {state}")
            self.icon.setToolTip(f"ARC Core · {state} · PID {pid} · Uptime {uptime}")

    app = QApplication(["arc-tray"])
    app.setStyleSheet(ARC_CORE_QT_STYLESHEET)
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        logger.info("No desktop system tray is available; skipping ARC tray icon.")
        return 0

    TrayController(app)
    return app.exec()


def main() -> int:
    """Run the child-process tray UI. Intended to be started by ARC Boot."""
    return _run_qt_tray()


if __name__ == "__main__":
    raise SystemExit(main())
