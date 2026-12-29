from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from arc.foundation.constants import ARC_DIR, LOG_FILE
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
            "ARC system tray is unavailable. Install ARC Core with its default "
            "desktop extra, or use a non-minimal installation."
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


def _service_log_path(service_id: str) -> Path | None:
    if service_id == "core":
        return Path(LOG_FILE).expanduser()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", service_id):
        return None
    return Path(ARC_DIR).expanduser() / "logs" / f"{service_id}.log"


def _run_qt_tray() -> int:
    try:
        from PySide6.QtCore import Qt, QThread, QTimer, Signal
        from PySide6.QtGui import (
            QAction,
            QColor,
            QDesktopServices,
            QIcon,
            QPainter,
            QPen,
            QPixmap,
            QTextCursor,
        )
        from PySide6.QtCore import QUrl
        from PySide6.QtWidgets import (
            QAbstractItemView,
            QApplication,
            QDialog,
            QHBoxLayout,
            QHeaderView,
            QLabel,
            QMenu,
            QMessageBox,
            QPlainTextEdit,
            QPushButton,
            QSystemTrayIcon,
            QTableWidget,
            QTableWidgetItem,
            QVBoxLayout,
        )
    except ImportError:
        logger.info("PySide6 is not installed; ARC tray process will exit.")
        return 0

    from arc.cli.control import request_control

    class ControlWorker(QThread):
        result_ready = Signal(str, object)

        def __init__(
            self,
            command: str,
            parameters: dict[str, object] | None = None,
            *,
            timeout: float = 5.0,
        ) -> None:
            super().__init__()
            self.command = command
            self.parameters = parameters or {}
            self.timeout = timeout

        def run(self) -> None:
            try:
                response = asyncio.run(
                    request_control(
                        self.command,
                        timeout=self.timeout,
                        **self.parameters,
                    )
                )
            except Exception as exc:
                logger.debug("ARC tray control request failed: %s", exc, exc_info=True)
                response = {"ok": False, "error": str(exc)}
            self.result_ready.emit(self.command, response)

    def _status_color(value: object) -> QColor | None:
        normalized = str(value).strip().casefold()
        if normalized in {"running", "ready", "healthy", "yes", "active", "started"}:
            return QColor(FORGE_DARK["success"])
        if normalized in {"failed", "error", "unhealthy", "not ready", "no", "crashed"}:
            return QColor(FORGE_DARK["error"])
        if normalized in {"starting", "restarting", "stopping", "pending"}:
            return QColor(FORGE_DARK["warning"])
        return None

    class ServiceLogWindow(QDialog):
        def __init__(self, service_id: str, parent: Any = None) -> None:
            super().__init__(parent)
            self.service_id = service_id
            self.path = _service_log_path(service_id)
            title = "ARC Core Logs" if service_id == "core" else f"{service_id} · Logs"
            self.setWindowTitle(title)
            self.setMinimumSize(760, 420)

            layout = QVBoxLayout(self)
            self.path_label = QLabel(str(self.path) if self.path else "Invalid service log path")
            self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(self.path_label)

            self.output = QPlainTextEdit()
            self.output.setReadOnly(True)
            self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.output.setPlaceholderText("No log entries yet.")
            layout.addWidget(self.output)

            buttons = QHBoxLayout()
            refresh_button = QPushButton("Refresh")
            copy_button = QPushButton("Copy")
            close_button = QPushButton("Close")
            refresh_button.clicked.connect(lambda _checked=False: self.refresh())
            copy_button.clicked.connect(lambda _checked=False: self.copy())
            close_button.clicked.connect(lambda _checked=False: self.close())
            buttons.addWidget(refresh_button)
            buttons.addWidget(copy_button)
            buttons.addStretch(1)
            buttons.addWidget(close_button)
            layout.addLayout(buttons)

            self._timer = QTimer(self)
            self._timer.setInterval(1500)
            self._timer.timeout.connect(self.refresh)
            self._timer.start()
            self.refresh()

        def refresh(self) -> None:
            if self.path is None:
                self.output.setPlainText("The service ID is invalid.")
                return
            try:
                with self.path.open("r", encoding="utf-8", errors="replace") as file:
                    lines = file.readlines()[-600:]
            except FileNotFoundError:
                self.output.setPlainText("No log file exists yet for this service.")
                return
            except OSError as exc:
                self.output.setPlainText(f"Could not read log file:\n{exc}")
                return

            self.output.setPlainText("".join(lines))
            cursor = self.output.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self.output.setTextCursor(cursor)

        def copy(self) -> None:
            QApplication.clipboard().setText(self.output.toPlainText())

        def closeEvent(self, event: Any) -> None:
            self._timer.stop()
            super().closeEvent(event)

    class InspectorWindow(QDialog):
        def __init__(self, controller: TrayController) -> None:
            super().__init__()
            self.controller = controller
            self._log_window: ServiceLogWindow | None = None
            self.setWindowTitle("ARC Core · Inspector")
            self.setMinimumSize(900, 520)

            layout = QVBoxLayout(self)
            self.summary = QLabel("Connecting to ARC Core…")
            self.summary.setWordWrap(True)
            layout.addWidget(self.summary)

            self.notice = QLabel("Select a service to manage it.")
            self.notice.setWordWrap(True)
            self.notice.setStyleSheet(f"color: {FORGE_DARK['text_secondary']};")
            layout.addWidget(self.notice)

            self.table = QTableWidget(0, 8)
            self.table.setHorizontalHeaderLabels(
                ["Service", "Version", "State", "Ready", "Health", "PID", "Uptime", "Restarts"]
            )
            self.table.setAlternatingRowColors(True)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.table.customContextMenuRequested.connect(self._show_service_menu)
            self.table.itemSelectionChanged.connect(self._update_controls)
            self.table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.ResizeToContents
            )
            self.table.horizontalHeader().setStretchLastSection(True)
            layout.addWidget(self.table)

            service_buttons = QHBoxLayout()
            self.start_button = QPushButton("Start Service")
            self.stop_button = QPushButton("Stop Service")
            self.restart_button = QPushButton("Restart Service")
            self.logs_button = QPushButton("View Logs")
            self.start_button.clicked.connect(lambda _checked=False: self._service_action("start_service"))
            self.stop_button.clicked.connect(lambda _checked=False: self._service_action("stop_service"))
            self.restart_button.clicked.connect(lambda _checked=False: self._service_action("restart_service"))
            self.logs_button.clicked.connect(lambda _checked=False: self._show_service_logs())
            service_buttons.addWidget(self.start_button)
            service_buttons.addWidget(self.stop_button)
            service_buttons.addWidget(self.restart_button)
            service_buttons.addWidget(self.logs_button)
            layout.addLayout(service_buttons)

            buttons = QHBoxLayout()
            self.refresh_button = QPushButton("Refresh")
            self.copy_button = QPushButton("Copy Diagnostics")
            close_button = QPushButton("Close")
            self.refresh_button.clicked.connect(lambda _checked=False: self.controller.refresh_status())
            self.copy_button.clicked.connect(lambda _checked=False: self.copy_diagnostics())
            close_button.clicked.connect(lambda _checked=False: self.close())
            buttons.addWidget(self.refresh_button)
            buttons.addWidget(self.copy_button)
            buttons.addStretch(1)
            buttons.addWidget(close_button)
            layout.addLayout(buttons)

            self._update_controls()
            self.render_status(controller.latest_status)

        def selected_service_id(self) -> str | None:
            row = self.table.currentRow()
            item = self.table.item(row, 0) if row >= 0 else None
            return item.text() if item is not None else None

        def _update_controls(self) -> None:
            service_id = self.selected_service_id()
            selected = service_id is not None
            row = self.table.currentRow()
            state_item = self.table.item(row, 2) if selected else None
            state = state_item.text().casefold() if state_item else ""
            running = state in {"running", "ready", "starting", "stopping"}
            transitional = state in {"starting", "stopping"}
            self.start_button.setEnabled(selected and not running and not self.controller.action_in_progress)
            self.stop_button.setEnabled(selected and running and not transitional and not self.controller.action_in_progress)
            self.restart_button.setEnabled(selected and not transitional and not self.controller.action_in_progress)
            self.logs_button.setEnabled(selected)
            self.refresh_button.setEnabled(not self.controller.action_in_progress)

        def render_status(self, response: dict[str, Any] | None) -> None:
            if not response or not response.get("ok"):
                self.summary.setText("ARC Core status is unavailable.")
                self.table.setRowCount(0)
                self._update_controls()
                return

            server = response.get("server")
            if not isinstance(server, dict):
                self.summary.setText("ARC Core is not running.")
                self.table.setRowCount(0)
                self._update_controls()
                return

            services = response.get("services")
            service_rows = services if isinstance(services, list) else []
            failed = sum(
                1 for service in service_rows
                if isinstance(service, dict) and str(service.get("state", "")).casefold() == "failed"
            )
            state = str(server.get("state", "running")).upper()
            self.summary.setText(
                f"ARC CORE  ·  {state}  ·  PID {server.get('pid', '—')}  ·  "
                f"Uptime {_format_duration(server.get('uptime_s'))}  ·  "
                f"{len(service_rows)} services  ·  {failed} failed\n"
                f"Started: {server.get('started_at') or '—'}"
            )

            selected = self.selected_service_id()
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
                dependencies = service.get("depends_on")
                tooltip_parts = []
                if reason:
                    tooltip_parts.append(str(reason))
                if isinstance(dependencies, list) and dependencies:
                    tooltip_parts.append("Depends on: " + ", ".join(str(item) for item in dependencies))
                tooltip_parts.append(
                    f"Restart policy: {service.get('restart_policy', 'unknown')} · "
                    f"Health policy: {service.get('health_policy', 'unknown')}"
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if column in (2, 3, 4):
                        status_color = _status_color(value)
                        if status_color is not None:
                            item.setForeground(status_color)
                    item.setToolTip("\n".join(tooltip_parts))
                    self.table.setItem(row, column, item)

            if selected:
                for row in range(self.table.rowCount()):
                    if self.table.item(row, 0) and self.table.item(row, 0).text() == selected:
                        self.table.selectRow(row)
                        break
            self._update_controls()

        def _service_action(self, command: str) -> None:
            service_id = self.selected_service_id()
            if service_id is None:
                return
            if command in {"stop_service", "restart_service"}:
                action = "stop" if command == "stop_service" else "restart"
                answer = QMessageBox.question(
                    self,
                    f"{action.title()} {service_id}?",
                    f"This will {action} the '{service_id}' service.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
            self.controller.run_service_action(command, service_id)

        def _show_service_menu(self, position: Any) -> None:
            index = self.table.indexAt(position)
            if index.isValid():
                self.table.selectRow(index.row())
            service_id = self.selected_service_id()
            if service_id is None:
                return
            menu = QMenu(self)
            start_action = menu.addAction("Start service")
            stop_action = menu.addAction("Stop service")
            restart_action = menu.addAction("Restart service")
            menu.addSeparator()
            logs_action = menu.addAction("View logs")
            chosen = menu.exec(self.table.viewport().mapToGlobal(position))
            if chosen == start_action:
                self._service_action("start_service")
            elif chosen == stop_action:
                self._service_action("stop_service")
            elif chosen == restart_action:
                self._service_action("restart_service")
            elif chosen == logs_action:
                self._show_service_logs()

        def _show_service_logs(self) -> None:
            service_id = self.selected_service_id()
            if service_id is None:
                return
            if self._log_window is None or self._log_window.service_id != service_id:
                self._log_window = ServiceLogWindow(service_id, self)
            self._log_window.refresh()
            self._log_window.show()
            self._log_window.raise_()
            self._log_window.activateWindow()

        def copy_diagnostics(self) -> None:
            payload = self.controller.latest_status or {"ok": False, "error": "No status response"}
            QApplication.clipboard().setText(json.dumps(payload, ensure_ascii=False, indent=2))
            self.notice.setText("Core status copied to the clipboard.")

        def set_notice(self, message: str) -> None:
            self.notice.setText(message)

    class TrayController:
        def __init__(self, app: QApplication) -> None:
            self.app = app
            self.inspector: InspectorWindow | None = None
            self._missed_status_checks = 0
            self._workers: set[ControlWorker] = set()
            self._status_worker: ControlWorker | None = None
            self.action_in_progress = False
            self.latest_status: dict[str, Any] | None = None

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
            self.status_action = QAction("ARC Core · Connecting…", self.menu)
            self.status_action.setEnabled(False)
            self.menu.addAction(self.status_action)
            self.menu.addSeparator()

            self.inspect_action = self.menu.addAction("Inspect ARC Core")
            self.inspect_action.triggered.connect(lambda _checked=False: self.show_inspector())
            self.refresh_action = self.menu.addAction("Refresh status")
            self.refresh_action.triggered.connect(lambda _checked=False: self.refresh_status())
            self.open_data_action = self.menu.addAction("Open ARC data directory")
            self.open_data_action.triggered.connect(lambda _checked=False: self.open_data_directory())
            self.menu.addSeparator()

            self.stop_action = self.menu.addAction("Stop ARC Core")
            self.stop_action.triggered.connect(lambda _checked=False: self.stop_core())
            self.quit_action = self.menu.addAction("Quit tray (keep Core running)")
            self.quit_action.triggered.connect(lambda _checked=False: self.app.quit())

            self.icon.setContextMenu(self.menu)
            self.icon.activated.connect(self._on_activated)
            self.icon.setToolTip("ARC Core · Connecting…")
            self.icon.show()

            self.timer = QTimer(app)
            self.timer.setInterval(2500)
            self.timer.timeout.connect(self.refresh_status)
            self.timer.start()
            self.refresh_status()

        def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
            if reason in {
                QSystemTrayIcon.ActivationReason.DoubleClick,
                QSystemTrayIcon.ActivationReason.Trigger,
            }:
                self.show_inspector()

        def show_inspector(self) -> None:
            if self.inspector is None:
                self.inspector = InspectorWindow(self)
                self.inspector.destroyed.connect(self._clear_inspector)
            self.inspector.render_status(self.latest_status)
            self.inspector.show()
            self.inspector.raise_()
            self.inspector.activateWindow()
            self.refresh_status()

        def _clear_inspector(self) -> None:
            self.inspector = None

        def open_data_directory(self) -> None:
            try:
                Path(ARC_DIR).expanduser().mkdir(parents=True, exist_ok=True, mode=0o700)
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(ARC_DIR).expanduser())))
            except OSError as exc:
                QMessageBox.warning(self.inspector, "ARC Core", f"Could not open ARC data directory:\n{exc}")

        def _track_worker(self, worker: ControlWorker) -> None:
            self._workers.add(worker)
            worker.finished.connect(lambda worker=worker: self._workers.discard(worker))
            worker.start()

        def refresh_status(self, _checked: bool = False) -> None:
            if self._status_worker is not None and self._status_worker.isRunning():
                return
            worker = ControlWorker("status", timeout=3.0)
            self._status_worker = worker
            worker.result_ready.connect(self._on_status_result)
            worker.finished.connect(lambda worker=worker: self._clear_status_worker(worker))
            self._track_worker(worker)

        def _clear_status_worker(self, worker: ControlWorker) -> None:
            if self._status_worker is worker:
                self._status_worker = None

        def _on_status_result(self, _command: str, response: dict[str, Any]) -> None:
            if not response.get("ok"):
                self._missed_status_checks += 1
                self.status_action.setText("ARC Core · Reconnecting…")
                if self.inspector is not None:
                    self.inspector.render_status(None)
                if self._missed_status_checks >= 4:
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

            self.latest_status = response
            self._missed_status_checks = 0
            state = str(server.get("state", "running")).title()
            pid = server.get("pid", "—")
            uptime = _format_duration(server.get("uptime_s"))
            self.status_action.setText(f"ARC Core · {state}")
            self.icon.setToolTip(f"ARC Core · {state} · PID {pid} · Uptime {uptime}")
            self.stop_action.setEnabled(state.casefold() not in {"stopping", "stopped"})
            if self.inspector is not None:
                self.inspector.render_status(response)

        def run_service_action(self, command: str, service_id: str) -> None:
            if self.action_in_progress:
                return
            self.action_in_progress = True
            if self.inspector is not None:
                self.inspector._update_controls()
                action_label = {
                    "start_service": "Starting",
                    "stop_service": "Stopping",
                    "restart_service": "Restarting",
                }.get(command, "Updating")
                self.inspector.set_notice(f"{action_label} {service_id}…")
            worker = ControlWorker(command, {"service": service_id}, timeout=40.0)
            worker.result_ready.connect(self._on_action_result)
            self._track_worker(worker)

        def _on_action_result(self, command: str, response: dict[str, Any]) -> None:
            self.action_in_progress = False
            if not response.get("ok"):
                QMessageBox.warning(
                    self.inspector,
                    "ARC Core",
                    str(response.get("error", f"{command} failed.")),
                )
                if self.inspector is not None:
                    self.inspector.set_notice(str(response.get("error", "Action failed.")))
                if self.inspector is not None:
                    self.inspector._update_controls()
                return

            service_id = str(response.get("service", "service"))
            if command == "start_service":
                dependencies = response.get("started_dependencies")
                suffix = (
                    " (started dependencies: " + ", ".join(str(item) for item in dependencies) + ")"
                    if isinstance(dependencies, list) and dependencies else ""
                )
                notice = f"Started {service_id}{suffix}."
            elif command == "stop_service":
                notice = f"Stopped {service_id}."
            else:
                notice = f"Restarted {service_id}."

            if self.inspector is not None:
                self.inspector.set_notice(notice)
                self.inspector._update_controls()
            self.refresh_status()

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
            if self.action_in_progress:
                return
            self.action_in_progress = True
            worker = ControlWorker("shutdown", timeout=5.0)
            worker.result_ready.connect(self._on_shutdown_result)
            self._track_worker(worker)

        def _on_shutdown_result(self, _command: str, response: dict[str, Any]) -> None:
            self.action_in_progress = False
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
            if self.inspector is not None:
                self.inspector.set_notice("Shutdown requested. Waiting for services to exit…")

    app = QApplication(["arc-tray"])
    app.setStyleSheet(ARC_CORE_QT_STYLESHEET)
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        logger.info("No desktop system tray is available; skipping ARC tray icon.")
        return 0

    # Keep the Python controller alive for the lifetime of the Qt event loop.
    # It owns every QAction callback, worker thread, menu and tray icon reference.
    controller = TrayController(app)
    return app.exec()


def main() -> int:
    """Run the child-process tray UI. Intended to be started by ARC Boot."""
    return _run_qt_tray()


if __name__ == "__main__":
    raise SystemExit(main())
