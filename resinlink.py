"""ResinLink desktop resin-printer manager."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import tempfile
import time
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal, QLockFile, QEvent, QPoint
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar, QPushButton, QMenu,
    QSizePolicy, QSplitter, QTabWidget, QButtonGroup, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QCheckBox, QDoubleSpinBox, QSpinBox, QSystemTrayIcon)

import resinlink_core as core
from resinlink_lan_camera import open_camera
from resinlink_paths import default_data_dir, default_download_dir
from resinlink_jobs import TransferQueue
from resinlink_storage import rename_local
from resinlink_preview import local_preview, printer_preview
from resinlink_print import control_print, set_timelapse, PARAMETERS, test_parameters, reported_parameters
from resinlink_slice import FIELDS as SLICE_FIELDS, inspect_slice, save_modified_slice
from resinlink_history import fetch_history, read_cache, locate_history_file, history_preview

CLOUD_PREFIX = 'cloud:'
# Saturn 4 Ultra 16K RTSP stream is H.264 1280x720 (documented at runtime); frames update this.
DEFAULT_CAMERA_RATIO = 16 / 9
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
STYLE = '''
QWidget { background:#171b1e; color:#e7ebed; font-family:"Segoe UI"; font-size:13px; }
QMainWindow { background:#171b1e; }
QWidget#sidebar { background:#101416; }
QLabel { background:transparent; }
QLabel#brand { font-size:23px; font-weight:650; color:#b9e4c7; }
QLabel#eyebrow { color:#88a093; font-size:11px; font-weight:600; }
QLabel#heading { font-size:23px; font-weight:600; }
QLabel#muted { color:#97a4aa; }
QLabel#metric { font-size:18px; font-weight:550; }
QPushButton { background:#262e33; border:1px solid #3c484e; border-radius:5px; padding:7px 11px; }
QPushButton:hover { background:#333e44; border-color:#6a7f77; }
QPushButton:pressed { background:#405149; }
QPushButton:disabled { color:#637077; border-color:#30383c; background:#1d2428; }
QPushButton#primary { background:#b9e4c7; color:#12281b; border-color:#b9e4c7; font-weight:600; }
QPushButton#primary:hover { background:#d0f0da; }
QPushButton#primary:disabled { background:#34483b; color:#7a9483; border-color:#34483b; }
QPushButton#danger { color:#f0b4ac; }
QPushButton#danger:disabled { color:#637077; }
QPushButton#segment { border-radius:0; padding:5px 10px; }
QPushButton#segment:checked { background:#b9e4c7; color:#12281b; border-color:#b9e4c7; font-weight:600; }
QLineEdit, QComboBox { border:1px solid #3b474c; background:#111719; border-radius:4px; padding:7px; selection-background-color:#406650; }
QLineEdit:focus { border-color:#9dceb0; }
QListWidget { background:#101416; border:0; outline:0; }
QListWidget::item { padding:13px 8px; margin:3px 0; border-radius:5px; }
QListWidget::item:selected { background:#273b30; color:#c9eed5; }
QListWidget::item:hover { background:#202b26; }
QTableWidget { background:#171b1e; alternate-background-color:#1b2024; border:1px solid #303a40; gridline-color:#293238; selection-background-color:#304d3a; selection-color:#eefaf2; }
QTableWidget::item { padding:7px; }
QHeaderView::section { background:#20272b; color:#9eacb3; padding:9px 7px; border:0; border-bottom:1px solid #354047; font-weight:500; }
QTabWidget::pane { border:0; border-top:1px solid #354047; }
QTabBar::tab { color:#95a3aa; padding:12px 19px; background:#171b1e; border-bottom:2px solid transparent; }
QTabBar::tab:selected { color:#c5ecd2; border-bottom:2px solid #b9e4c7; }
QProgressBar { border:0; background:#283238; border-radius:3px; height:6px; text-align:center; }
QProgressBar::chunk { background:#b9e4c7; border-radius:3px; }
QSplitter::handle { background:#303a40; width:1px; }
QScrollBar:vertical { background:#171b1e; width:10px; }
QScrollBar::handle:vertical { background:#465259; min-height:30px; border-radius:4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QToolTip { color:#e9f2ed; background:#293a30; border:1px solid #617b69; padding:5px; }
'''


def label(text, kind=None):
    result = QLabel(text)
    if kind:
        result.setObjectName(kind)
    return result


class SingleLineLabel(QLabel):
    """Elide long paths without increasing either pane's row height or width."""
    def __init__(self, text='', kind='muted'):
        super().__init__()
        self.full_text='';self.note=''
        self.setObjectName(kind)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.fontMetrics().height()+4)
        self.setText(text)

    def setText(self, text):
        self.full_text=str(text).replace('\n',' ')
        self.render_text()

    def setToolTip(self, text):
        self.note=str(text or '')
        self.render_text()

    def render_text(self):
        super().setText(self.fontMetrics().elidedText(self.full_text,Qt.TextElideMode.ElideMiddle,max(0,self.contentsRect().width())))
        super().setToolTip(self.full_text+('\n'+self.note if self.note else ''))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.render_text()


def button(text, action, kind=None):
    result = QPushButton(text)
    result.clicked.connect(action)
    if kind:
        result.setObjectName(kind)
    return result


def human_size(size):
    if size is None:
        return '—'
    return f'{size / 1073741824:.2f} GiB' if size >= 1073741824 else f'{size / 1048576:.1f} MiB'


def duration(ms):
    seconds = max(0, int(ms / 1000))
    return f'{seconds // 3600}h {(seconds % 3600) // 60:02d}m' if seconds >= 3600 else f'{seconds // 60}m {seconds % 60:02d}s'


def telemetry_number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def print_times(job, active):
    elapsed = telemetry_number(job.get('CurrentTicks')) if active else None
    total = telemetry_number(job.get('TotalTicks')) if active else None
    if elapsed is None or elapsed < 0:
        return 'Elapsed —   ·   Remaining —'
    remaining = '~' + duration(total - elapsed) if total and total > elapsed else '—'
    return f'Elapsed {duration(elapsed)}   ·   Remaining {remaining}'


def temperatures(*sources):
    def reading(*keys):
        for source in sources:
            for key in keys:
                value = telemetry_number(source.get(key))
                if value is not None:
                    return f'{value:.0f} °C'
        return '—'
    return reading('TempOfTank', 'TempOfResin', 'TempOfBox'), reading('TempOfUVLED')


def app_icon():
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor('#14231b'))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(0, 0, 128, 128, 24, 24)
    painter.setPen(QPen(QColor('#b9e4c7'), 7))
    painter.drawLine(35, 37, 64, 84)
    painter.drawLine(93, 37, 64, 84)
    painter.drawLine(35, 37, 93, 37)
    painter.setBrush(QColor('#b9e4c7'))
    for x, y in [(35, 37), (93, 37), (64, 84)]:
        painter.drawEllipse(x-9, y-9, 18, 18)
    painter.end()
    return QIcon(pixmap)


class Events(QObject):
    result = Signal(str, object, object)
    monitor = Signal(str, object)
    queue = Signal(object)
    camera = Signal(str, object)
    camera_state = Signal(str, str)
    preview = Signal(object, object, str)


class Monitor:
    def __init__(self, printer, events):
        self.printer, self.events = printer, events
        self.stop = threading.Event()
        self.token = uuid.uuid4().hex
        threading.Thread(target=self.loop, daemon=True, name='printer-status').start()

    def loop(self):
        while not self.stop.is_set():
            try:
                with core.SDCP(self.printer, timeout=4) as client:
                    client.ws.settimeout(1)
                    last_refresh = 0
                    status_at = None
                    while not self.stop.is_set():
                        now = time.monotonic()
                        if now - last_refresh >= 5:
                            client.send(0)
                            client.send(1)
                            last_refresh = now
                        try:
                            message = client.receive()
                            if isinstance(message.get('Status'), dict):
                                status_at = time.monotonic()
                        except core.websocket.WebSocketTimeoutException:
                            continue
                        if client.latest_status:
                            if not self.stop.is_set():
                                self.events.monitor.emit(self.printer.board, {'status': client.latest_status,
                                    'attributes': client.latest_attributes, 'online': True, '_monitor_token': self.token,
                                    'status_at': status_at})
            except Exception as exc:
                if not self.stop.is_set():
                    self.events.monitor.emit(self.printer.board, {'online': False, 'error': str(exc), '_monitor_token': self.token})
                self.stop.wait(3)


class Camera:
    def __init__(self, printer, events):
        self.printer, self.events = printer, events
        self.token = uuid.uuid4().hex
        self.stop = threading.Event()
        threading.Thread(target=self.loop, daemon=True, name='printer-camera').start()

    def loop(self):
        capture = None
        try:
            self.events.camera_state.emit(self.token, 'Connecting to camera…')
            url = core.camera_url(self.printer)
            import cv2
            capture, frame, transport = open_camera(url, self.stop, cv2)
            last = 0
            while not self.stop.is_set():
                if time.monotonic() - last >= 0.09:
                    height, width = frame.shape[:2]
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888).copy()
                    self.events.camera.emit(self.token, image)
                    suffix = f' · {transport.upper()}' if transport else ''
                    self.events.camera_state.emit(self.token, f'Live · {width} × {height}{suffix}')
                    last = time.monotonic()
                ok, frame = capture.read()
                if not ok or frame is None:
                    if transport == 'udp' and not self.stop.is_set():
                        capture.release()
                        capture = None
                        self.events.camera_state.emit(self.token, 'Trying TCP camera transport…')
                        capture, frame, transport = open_camera(url, self.stop, cv2, ('tcp',))
                        continue
                    raise RuntimeError('Local camera stream ended. Check the network and close other viewers before reconnecting.')
        except Exception as exc:
            if not self.stop.is_set():
                self.events.camera_state.emit(self.token, 'Camera unavailable: ' + str(exc))
        finally:
            if capture:
                capture.release()
            if self.stop.is_set():
                self.events.camera_state.emit(self.token, 'Camera stopped')


def file_table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().hide()
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setSortingEnabled(True)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for index in range(1, len(headers)):
        table.horizontalHeader().setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
    table.verticalHeader().setDefaultSectionSize(37)
    table.sortItems(0, Qt.SortOrder.AscendingOrder)
    return table


class NumberItem(QTableWidgetItem):
    def __init__(self, text, value):
        super().__init__(text)
        self.number = value if value is not None else -1

    def __lt__(self, other):
        return self.number < getattr(other, 'number', -1)


def scaled_camera_frame(image, label):
    """Scale a camera frame to the label, keeping its aspect ratio (centred crop-free)."""
    frame = label.frameWidth() * 2
    target = label.size()
    target.setWidth(max(1, target.width() - frame))
    target.setHeight(max(1, target.height() - frame))
    return QPixmap.fromImage(image).scaled(target, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


class CameraPopup(QDialog):
    """Larger camera viewer in its own resizable window. Shows the frames the main window already
    receives, so it never opens a second connection to the printer camera."""

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Window)
        self.owner = owner
        self.image = None
        self.setWindowTitle('Camera · ResinLink')
        self.resize(960, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        self.view = QLabel('Start the camera to view this printer.')
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setObjectName('cameraFrame')
        self.view.setStyleSheet('QLabel#cameraFrame {background:#000; color:#73828a;}')
        self.view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.view.setMinimumSize(320, 180)
        layout.addWidget(self.view, 1)
        self.overlay = QWidget(self.view)
        self.overlay.setObjectName('printOverlay')
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.overlay.setMaximumWidth(660)
        self.overlay.setStyleSheet("""
            QWidget#printOverlay {background:rgba(10,15,18,198); border-radius:9px;}
            QLabel {background:transparent; color:#fff; font-size:14px;}
            QProgressBar {background:rgba(255,255,255,50); border-radius:2px;}
            QProgressBar::chunk {background:#90ebbc; border-radius:2px;}
        """)
        hud = QVBoxLayout(self.overlay)
        hud.setContentsMargins(14, 9, 14, 11)
        hud.setSpacing(6)
        self.frame_layout = QVBoxLayout(self.view)
        self.frame_layout.setContentsMargins(12, 0, 12, 12)
        self.frame_layout.addStretch()
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self.overlay, 1000)
        row.addStretch()
        self.frame_layout.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        summary = QHBoxLayout()
        summary.setContentsMargins(0, 0, 0, 0)
        summary.setSpacing(14)
        self.state = QLabel()
        self.job = QLabel()
        self.job.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.layers = QLabel()
        self.details = QLabel()
        for field in (self.state, self.job, self.layers, self.details):
            field.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        self.details.setStyleSheet('color:#e2eaef; font-size:13px;')
        summary.addWidget(self.state)
        summary.addWidget(self.job, 1)
        summary.addWidget(self.layers)
        hud.addLayout(summary)
        hud.addWidget(self.details)
        hud.addWidget(self.progress)
        bar = QHBoxLayout()
        bar.setContentsMargins(10, 0, 10, 2)
        self.status = QLabel('Camera off')
        self.status.setWordWrap(True)
        self.status.setObjectName('muted')
        bar.addWidget(self.status, 1)
        self.overlay_toggle = QCheckBox('Status overlay')
        self.overlay_toggle.setChecked(True)
        self.overlay_toggle.toggled.connect(self.overlay.setVisible)
        bar.addWidget(self.overlay_toggle)
        self.fullscreen_button = QPushButton('Full screen (F11)')
        self.fullscreen_button.clicked.connect(self.toggle_fullscreen)
        bar.addWidget(self.fullscreen_button)
        close = QPushButton('Close (Esc)')
        close.clicked.connect(self.close)
        bar.addWidget(close)
        self.bar_widget = QWidget()
        self.bar_widget.setLayout(bar)
        layout.addWidget(self.bar_widget)
        self.job.installEventFilter(self)

    def sync_status(self):
        window = self.owner
        name = window.printer_title.text() if window.selected else 'No printer selected'
        self.setWindowTitle(f'{name} · Camera · ResinLink')
        state = window.state_label.text()
        color = '#ffca80' if state in ('Paused', 'Pausing', 'Stopping') else '#b9e4c7'
        self.state.setStyleSheet(f'font-size:15px; font-weight:600; color:{color};')
        self.state.setText(state)
        active = state in ('Printing', 'Paused', 'Pausing', 'Stopping')
        self.short_job = window.job_label.text() if active else name
        self.job.setToolTip(f'{name}   ·   {self.short_job}' if active else name)
        self.fit_job()
        self.progress.setVisible(active)
        self.layers.setVisible(active)
        if active:
            value = max(0, window.print_progress.value())
            self.progress.setValue(value)
            layers = window.layer_label.text().split('  ·  ')[0]
            self.layers.setText(f'{layers}   ·   {value}%')
        fields = [window.time_label.text()] if active else []
        if window.selected and window.job_label.text() != 'Waiting for printer':
            fields.append(window.temp_label.text())
        self.details.setText('     |     '.join(fields))
        self.details.setVisible(bool(fields))

    def fit_job(self):
        metrics = self.job.fontMetrics()
        text = self.job.toolTip()
        width = max(0, self.job.width())
        if metrics.horizontalAdvance(text) > width:
            text = getattr(self, 'short_job', text)
        self.job.setText(metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, width))

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize and obj is self.job:
            self.fit_job()
        return super().eventFilter(obj, event)

    def show_frame(self, image, status=''):
        self.image = image
        self.status.setText(status or '')
        if image is not None and not image.isNull():
            frame = scaled_camera_frame(image, self.view)
            self.view.setPixmap(frame)
            bottom = max(0, self.view.height() - frame.height()) // 2
            if self.frame_layout.contentsMargins().bottom() != bottom + 12:
                self.frame_layout.setContentsMargins(12, 0, 12, bottom + 12)
        else:
            self.frame_layout.setContentsMargins(12, 0, 12, 12)
            self.view.setPixmap(QPixmap())
            self.view.setText('Start the camera to view this printer.')

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self.fullscreen_button.setText('Exit full screen (F11)' if self.isFullScreen() else 'Full screen (F11)')
        QTimer.singleShot(0, self.repaint_frame)

    def repaint_frame(self):
        self.show_frame(self.image, self.status.text())

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
            return
        if event.key() == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self.toggle_fullscreen()
            else:
                self.close()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.repaint_frame()


class MainWindow(QMainWindow):
    def __init__(self, data_dir=None, offline=False, experimental_parameters=False):
        super().__init__()
        self.offline = offline
        self.experimental_parameters = experimental_parameters
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.data_dir / 'settings.json'
        try:
            self.settings = json.loads(self.settings_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            self.settings = {}
        self.printers = {}
        for values in self.settings.get('printers', []):
            try:
                p = core.Printer(**values)
                core.private_ip(p.ip)
                p.storage = core.storage_path(p.storage)
                p.usb_storage = core.storage_path(p.usb_storage)
                self.printers[p.board] = p
            except (TypeError, ValueError):
                pass
        self.selected = None
        self.monitors = {}
        self.states = {}
        self.pause_alerts = {}
        self.files = []
        self.local_files = []
        self.camera_worker = None
        self.camera_image = None
        self.pending = {}
        self.last_queue_states = {}
        self.console_credentials = {}
        self.remote_directory = ''
        self.hover_target = None
        self.preview_cache = OrderedDict()
        self.preview_pending = set()
        self.preview_slots = threading.Semaphore(2)
        self.events = Events()
        self.events.result.connect(self.on_result)
        self.events.monitor.connect(self.on_monitor)
        self.events.queue.connect(self.on_queue)
        self.events.camera.connect(self.on_camera)
        self.events.camera_state.connect(self.on_camera_state)
        self.events.preview.connect(self.preview_ready)
        self.setWindowTitle(f'ResinLink — LAN Printer Manager {core.VERSION}')
        self.setWindowIcon(app_icon())
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip('ResinLink printer alerts')
        self.tray.messageClicked.connect(self.show_alert_window)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        self.resize(1500, 930)
        self.setMinimumSize(1120, 760)
        from resinlink_cloud_ui import CloudController
        self.cloud = CloudController(self.data_dir, self.settings, self.save_settings, parent=self)
        mode = self.settings.get('printer_list_mode', 'local')
        self.list_mode = mode if mode in ('local', 'cloud') else 'local'
        self.build()
        self.build_hover_preview()
        self.cloud.printers_changed.connect(self.on_cloud_printers)
        self.cloud.account_changed.connect(self.on_cloud_account)
        self.cloud.state_changed.connect(self.on_cloud_state)
        self.cloud.status_changed.connect(self.on_cloud_status)
        self.cloud.message.connect(lambda text: self.statusBar().showMessage(text, 8000))
        self.transfers = TransferQueue(self.data_dir, self.events.queue.emit, self.console_credentials.get)
        self.on_queue(self.transfers.snapshot())
        self.refresh_printer_list()
        default_folder = default_download_dir(self.data_dir)
        self.local_folder = Path(self.settings.get('local_folder', str(default_folder)))
        self.load_local()
        self.statusBar().showMessage('Ready · LAN connections only')
        self.on_cloud_account()
        if self.list_mode == 'cloud':
            self.set_list_mode('cloud', ask=False)
        from resinlink_update_ui import UpdateController
        self.updater = UpdateController(self, self.data_dir, self.settings, self.save_settings, core.VERSION, offline)
        if not offline:
            QTimer.singleShot(250, self.scan)
            QTimer.singleShot(1200, self.cloud.start)

    def build(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        sidebar = QWidget()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(240)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 25, 18, 18)
        side.addWidget(label('ResinLink', 'brand'))
        side.addWidget(label('LAN PRINTER MANAGER', 'eyebrow'))
        side.addSpacing(28)
        row = QHBoxLayout()
        row.addWidget(label('PRINTERS', 'eyebrow'))
        row.addStretch()
        self.scan_button = button('Discover', self.scan_or_refresh)
        row.addWidget(self.scan_button)
        side.addLayout(row)
        modes = QHBoxLayout()
        modes.setSpacing(0)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.local_mode_button = QPushButton('Local')
        self.cloud_mode_button = QPushButton('Cloud')
        for b, m, tip in ((self.local_mode_button, 'local', 'Printers found on your local network (LAN)'),
                          (self.cloud_mode_button, 'cloud', 'Printers bound to your ELEGOO account (over the internet)')):
            b.setObjectName('segment')
            b.setCheckable(True)
            b.setToolTip(tip)
            b.clicked.connect(lambda checked=False, value=m: self.set_list_mode(value))
            self.mode_group.addButton(b)
            modes.addWidget(b, 1)
        self.local_mode_button.setChecked(self.list_mode == 'local')
        self.cloud_mode_button.setChecked(self.list_mode == 'cloud')
        side.addLayout(modes)
        self.device_list = QListWidget()
        self.device_list.currentItemChanged.connect(self.select_printer)
        side.addWidget(self.device_list, 1)
        self.network_hint = label('Discover printers on your network, or add one by IP.', 'muted')
        self.network_hint.setWordWrap(True)
        side.addWidget(self.network_hint)
        self.add_ip_button = button('+ Add printer by IP', self.add_ip)
        side.addWidget(self.add_ip_button)
        self.pair_button = button('Add printer to cloud…', self.open_pair)
        self.pair_button.setToolTip('Bind a printer to your ELEGOO account with the 6-letter PIN from its Bind device screen.')
        self.pair_button.setVisible(self.list_mode == 'cloud')
        side.addWidget(self.pair_button)
        side.addWidget(button('Connection settings', self.connection_settings))
        self.cloud_button = button('Cloud control (ELEGOO)', self.open_cloud)
        self.cloud_button.setToolTip('Sign in to ELEGOO cloud for Z, light, exposure and rename controls (internet required).')
        side.addWidget(self.cloud_button)
        side.addWidget(button('Updates…', lambda: self.updater.preferences()))
        side.addSpacing(16)
        side.addWidget(label(f'Version {core.VERSION} · SDCP resin', 'muted'))
        outer.addWidget(sidebar)

        body = QWidget()
        main = QVBoxLayout(body)
        main.setContentsMargins(26, 24, 26, 16)
        main.setSpacing(14)
        heading = QHBoxLayout()
        titles = QVBoxLayout()
        self.printer_title = label('Your printer workspace', 'heading')
        self.printer_subtitle = label('Discover a printer to browse files and see its status.', 'muted')
        titles.addWidget(self.printer_title)
        titles.addWidget(self.printer_subtitle)
        heading.addLayout(titles, 1)
        self.state_label = label('Not connected', 'metric')
        heading.addWidget(self.state_label)
        main.addLayout(heading)

        workspace = QWidget()
        main.addWidget(workspace, 1)
        work = QVBoxLayout(workspace)
        work.setContentsMargins(0, 18, 0, 0)
        work.setSpacing(15)
        self.attention_banner = label('')
        self.attention_banner.setWordWrap(True)
        self.attention_banner.setStyleSheet('background:#493b20; color:#ffe1a3; padding:10px; border:1px solid #94743b; border-radius:4px;')
        self.attention_banner.hide()
        work.addWidget(self.attention_banner)
        live_row = QHBoxLayout()
        live_row.setSpacing(24)
        camera_box = QVBoxLayout()
        self.camera_ratio = DEFAULT_CAMERA_RATIO
        self.camera_popup = None
        self.camera_view = QLabel('LIVE CAMERA\n\nStart the camera to view this printer.')
        self.camera_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.camera_view.setMinimumSize(160, 120)
        self.camera_view.setMaximumHeight(235)
        self.camera_view.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.camera_view.setToolTip('Double-click to open the camera in a larger window.')
        camera_box.setAlignment(self.camera_view, Qt.AlignmentFlag.AlignLeft)
        self.camera_view.installEventFilter(self)
        self.camera_view.setStyleSheet('background:#0b1012; color:#73828a; border:1px solid #303a40; border-radius:5px;')
        camera_box.addWidget(self.camera_view)
        camera_controls = QHBoxLayout()
        self.camera_status = label('Camera off', 'muted')
        self.camera_status.setWordWrap(True)
        camera_controls.addWidget(self.camera_status, 1)
        self.camera_button = button('Start camera', self.toggle_camera)
        camera_controls.addWidget(self.camera_button)
        self.camera_enlarge_button = button('⤢ Enlarge', self.open_camera_popup)
        self.camera_enlarge_button.setToolTip('Open the camera in a separate resizable window (or double-click the video). F11: full screen, Esc: close.')
        camera_controls.addWidget(self.camera_enlarge_button)
        camera_box.addLayout(camera_controls)
        live_row.addLayout(camera_box, 0)

        telemetry = QVBoxLayout()
        telemetry_info = QVBoxLayout()
        telemetry_info.addWidget(label('CURRENT PRINT', 'eyebrow'))
        self.job_label = label('No active print', 'metric')
        self.job_label.setWordWrap(True)
        telemetry_info.addWidget(self.job_label)
        self.print_progress = QProgressBar()
        self.print_progress.setTextVisible(False)
        self.print_progress.setFixedHeight(7)
        telemetry_info.addWidget(self.print_progress)
        self.layer_label = label('Layers —', 'muted')
        telemetry_info.addWidget(self.layer_label)
        self.time_label = label('Elapsed —   ·   Remaining —', 'muted')
        telemetry_info.addWidget(self.time_label)
        self.temp_label = label('Tank —   ·   UV LED —', 'metric')
        telemetry_info.addWidget(self.temp_label)
        self.memory_label = label('Storage —   ·   Release film —', 'muted')
        telemetry_info.addWidget(self.memory_label)
        self.connection_label = label('Waiting for printer status', 'muted')
        self.connection_label.setWordWrap(True)
        telemetry_info.addWidget(self.connection_label)
        telemetry_info.addStretch()
        telemetry_body = QHBoxLayout()
        telemetry_body.setSpacing(16)
        telemetry_body.addLayout(telemetry_info, 1)
        from resinlink_cloud_ui import CloudSection
        self.cloud_section = CloudSection(self.cloud, self.cloud_serial, self.lan_printing, self.open_cloud)
        telemetry_body.addWidget(self.cloud_section, 0, Qt.AlignmentFlag.AlignTop)
        telemetry.addLayout(telemetry_body)
        print_controls=QHBoxLayout()
        self.pause_button=button('Pause',lambda:self.current_print_action('pause'))
        self.resume_button=button('Resume',lambda:self.current_print_action('resume'))
        self.stop_button=button('Stop…',lambda:self.current_print_action('stop'),'danger')
        self.print_settings_button=button('Adjust active job…',self.print_settings)
        self.print_settings_button.setVisible(self.experimental_parameters)
        self.camera_settings_button=button('Timelapse…',self.print_settings)
        for b in (self.pause_button,self.resume_button,self.stop_button,self.print_settings_button,self.camera_settings_button):
            print_controls.addWidget(b)
        print_controls.addStretch()
        telemetry.addLayout(print_controls)
        live_row.addLayout(telemetry, 1)
        live_row.addStretch(0)
        work.addLayout(live_row)

        panes = QSplitter(Qt.Orientation.Horizontal)
        local = QWidget()
        local_layout = QVBoxLayout(local)
        local_layout.setContentsMargins(0, 0, 12, 0)
        local_bar = QHBoxLayout()
        local_bar.addWidget(label('THIS PC', 'eyebrow'))
        local_bar.addStretch()
        local_bar.addWidget(button('Choose folder', self.choose_local))
        local_bar.addWidget(button('Refresh', self.load_local))
        local_layout.addLayout(local_bar)
        self.local_path = SingleLineLabel()
        self.local_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        local_layout.addWidget(self.local_path)
        self.local_search = QLineEdit()
        self.local_search.setPlaceholderText('Filter local slices…')
        self.local_search.textChanged.connect(self.filter_local)
        local_layout.addWidget(self.local_search)
        self.local_table = file_table(['File', 'Size'])
        self.local_table.itemSelectionChanged.connect(self.update_actions)
        self.local_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.local_table.customContextMenuRequested.connect(self.local_context_menu)
        local_layout.addWidget(self.local_table, 1)
        local_actions = QHBoxLayout()
        self.edit_slice_button=button('Edit file settings…',self.edit_selected_slice)
        local_actions.addWidget(self.edit_slice_button)
        self.upload_button = button('Upload selected →', self.upload_selected, 'primary')
        local_actions.addWidget(self.upload_button)
        self.upload_print_button=button('Upload & print…',self.print_selected_local)
        local_actions.addWidget(self.upload_print_button)
        local_actions.addWidget(button('Open folder', lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.local_folder)))))
        local_actions.addStretch()
        local_layout.addLayout(local_actions)
        panes.addWidget(local)

        remote = QWidget()
        remote_layout = QVBoxLayout(remote)
        remote_layout.setContentsMargins(12, 0, 0, 0)
        remote_bar = QHBoxLayout()
        remote_bar.addWidget(label('PRINTER FILES', 'eyebrow'))
        self.storage_selector = QComboBox()
        self.storage_selector.addItem('Internal', 'internal')
        self.storage_selector.addItem('USB drive', 'usb')
        self.storage_selector.currentIndexChanged.connect(self.storage_changed)
        remote_bar.addWidget(self.storage_selector)
        remote_bar.addStretch()
        self.up_button = button('↑ Up', self.remote_up)
        self.up_button.setEnabled(False)
        remote_bar.addWidget(self.up_button)
        self.refresh_button = button('Refresh files', self.refresh_files)
        self.storage_selector.setFixedHeight(self.refresh_button.sizeHint().height())
        remote_bar.addWidget(self.refresh_button)
        self.history_button=button('History…',self.show_print_history)
        remote_bar.addWidget(self.history_button)
        remote_layout.addLayout(remote_bar)
        self.file_summary = SingleLineLabel('Select a printer to view internal files.')
        remote_layout.addWidget(self.file_summary)
        self.remote_search = QLineEdit()
        self.remote_search.setPlaceholderText('Filter printer slices…')
        self.remote_search.textChanged.connect(self.filter_remote)
        remote_layout.addWidget(self.remote_search)
        self.remote_table = file_table(['File', 'Size'])
        self.remote_table.itemSelectionChanged.connect(self.update_actions)
        self.remote_table.itemDoubleClicked.connect(self.remote_open)
        self.remote_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.remote_table.customContextMenuRequested.connect(self.remote_context_menu)
        remote_layout.addWidget(self.remote_table, 1)
        remote_actions = QHBoxLayout()
        self.download_button = button('← Download', self.download_selected, 'primary')
        self.relay_button = button('Send to printer…', self.relay_selected)
        self.delete_button = button('Delete', self.delete_selected, 'danger')
        self.start_print_button=button('Print…',self.print_selected_remote,'primary')
        for b in (self.download_button, self.start_print_button, self.relay_button, self.delete_button):
            remote_actions.addWidget(b)
        remote_actions.addStretch()
        remote_layout.addLayout(remote_actions)
        panes.addWidget(remote)
        panes.setSizes([500, 650])
        work.addWidget(panes, 1)
        self.selection_label = label('Select files to transfer. Ctrl-click or Shift-click selects several.', 'muted')
        work.addWidget(self.selection_label)
        transfer_page = QFrame()
        transfer_page.setStyleSheet('QFrame { border-top:1px solid #354047; }')
        transfer_layout = QVBoxLayout(transfer_page)
        transfer_layout.setContentsMargins(0, 10, 0, 0)
        transfer_top = QHBoxLayout()
        self.transfer_summary = label('No transfers running', 'muted')
        transfer_top.addWidget(self.transfer_summary, 1)
        self.transfer_progress = QProgressBar()
        self.transfer_progress.setMinimumWidth(180)
        self.transfer_progress.setMaximumWidth(260)
        self.transfer_progress.setFixedHeight(15)
        transfer_top.addWidget(self.transfer_progress)
        self.cancel_transfer_button = button('Cancel', self.cancel_jobs)
        self.retry_transfer_button = button('Retry failed', self.retry_jobs)
        transfer_top.addWidget(self.cancel_transfer_button)
        transfer_top.addWidget(self.retry_transfer_button)
        self.details_button = button('Details', self.toggle_transfer_details)
        transfer_top.addWidget(self.details_button)
        transfer_layout.addLayout(transfer_top)
        self.transfer_details = QWidget()
        details = QVBoxLayout(self.transfer_details)
        details.setContentsMargins(0, 0, 0, 0)
        self.queue_table = file_table(['File / operation', 'Route', 'Status', 'Progress'])
        self.queue_table.setSortingEnabled(False)
        self.queue_table.setMaximumHeight(130)
        self.queue_table.itemSelectionChanged.connect(self.show_job_detail)
        details.addWidget(self.queue_table)
        self.queue_detail = label('Select a transfer for details.', 'muted')
        self.queue_detail.setWordWrap(True)
        self.queue_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        details.addWidget(self.queue_detail)
        details.addWidget(button('Clear finished', lambda: self.transfers.clear_finished()))
        self.transfer_details.hide()
        transfer_layout.addWidget(self.transfer_details)
        main.addWidget(transfer_page)
        outer.addWidget(body, 1)
        self.update_actions()

    def save_settings(self):
        self.settings['printers'] = [p.serializable() for p in self.printers.values()]
        self.settings['local_folder'] = str(self.local_folder)
        if not self.data_dir.is_dir():
            return  # data folder removed (e.g. a late discovery result after shutdown)
        tmp = self.settings_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.settings, indent=2), encoding='utf-8')
        tmp.replace(self.settings_path)

    def task(self, key, work, callback):
        if key in self.pending:
            return
        self.pending[key] = callback
        def run():
            try:
                value, error = work(), None
            except Exception as exc:
                value, error = None, str(exc)
            try:
                self.events.result.emit(key, value, error)
            except RuntimeError:
                pass  # The window was closed while the operation was finishing.
        threading.Thread(target=run, daemon=True, name=key).start()

    def on_result(self, key, value, error):
        callback = self.pending.pop(key, None)
        if key == 'discovery':
            self.scan_button.setEnabled(True)
            self.scan_button.setText('Discover')
        if key.startswith('files:'):
            self.refresh_button.setEnabled(bool(self.selected))
        if error:
            self.statusBar().showMessage(error)
            if not key.startswith('files:') or key == 'files:' + str(self.selected):
                QMessageBox.warning(self, 'Connection problem', error)
            return
        if callback:
            try:
                callback(value)
            except Exception as exc:
                QMessageBox.warning(self, 'Operation failed', str(exc))

    def scan(self):
        if self.offline or 'discovery' in self.pending:
            return
        self.scan_button.setEnabled(False)
        self.scan_button.setText('Scanning…')
        known = [p.ip for p in self.printers.values()]
        self.network_hint.setText('Discovering SDCP printers across connected LAN adapters…')
        self.task('discovery', lambda: core.discover(known), self.found_printers)

    def found_printers(self, printers):
        for p in printers:
            previous = self.printers.get(p.board)
            if previous:
                p.storage = previous.storage
                p.usb_storage = previous.usb_storage
                p.name = previous.name
            self.printers[p.board] = p
            if p.board not in self.monitors:
                self.monitors[p.board] = Monitor(p, self.events)
            elif self.monitors[p.board].printer.ip != p.ip:
                self.monitors[p.board].stop.set()
                self.monitors[p.board] = Monitor(p, self.events)
        self.refresh_printer_list()
        self.network_hint.setText(f'{len(printers)} printer(s) found on this scan. If one is missing, add its IP.')
        self.save_settings()
        if not self.selected and self.printers and self.list_mode == 'local':
            self.device_list.setCurrentRow(0)
        self.statusBar().showMessage(f'Discovery complete · {len(printers)} printer(s) responded')

    def refresh_printer_list(self):
        selected = self.selected
        self.device_list.blockSignals(True)
        self.device_list.clear()
        chosen = None
        if self.list_mode == 'cloud':
            for cp in self.cloud.printers:
                board = CLOUD_PREFIX + cp.serial
                live = self.cloud.serial == cp.serial
                status = {'connected': 'Online (cloud)', 'connecting': 'Connecting…', 'offline': 'Offline — retrying',
                          'kicked': 'Paused — in use elsewhere'}.get(self.cloud.state, 'Cloud') if live else 'Cloud'
                if live and self.cloud.connected and self.cloud.status:
                    status = 'Printing (cloud)' if self.cloud.status.get('printing') else 'Idle (cloud)'
                item = QListWidgetItem(f'☁ {cp.name}\nELEGOO cloud  ·  {status}')
                item.setData(Qt.ItemDataRole.UserRole, board)
                item.setToolTip(f'{cp.model}\nSerial {cp.serial}\nControlled through the ELEGOO cloud')
                self.device_list.addItem(item)
                if board == selected:
                    chosen = item
            if chosen:
                self.device_list.setCurrentItem(chosen)
            self.device_list.blockSignals(False)
            return
        cloud_serials = self.cloud.serials() if self.cloud.signed_in else set()
        for board, p in self.printers.items():
            state = self.states.get(board, {})
            status = core.machine_status(state.get('status', {})) if state.get('online') else 'Connecting / offline'
            item = QListWidgetItem(f'{p.name}\n{p.ip}  ·  {status}' + ('  ·  ☁' if board in cloud_serials else ''))
            item.setData(Qt.ItemDataRole.UserRole, board)
            item.setToolTip(f'{p.model}\nFirmware {p.firmware}\n{p.ip}')
            self.device_list.addItem(item)
            if board == selected:
                chosen = item
        if chosen:
            self.device_list.setCurrentItem(chosen)
        self.device_list.blockSignals(False)

    def add_ip(self):
        value, ok = QInputDialog.getText(self, 'Add printer', 'Printer IPv4 address:')
        if not ok or not value.strip():
            return
        try:
            ip = core.private_ip(value.strip())
        except ValueError as exc:
            QMessageBox.warning(self, 'Invalid address', str(exc))
            return
        def done(printers):
            matching = [p for p in printers if p.ip == ip]
            if not matching:
                raise RuntimeError('No SDCP discovery response from that IP. Check power, Wi-Fi, and firewall.')
            self.found_printers(matching)
        self.task('manual-discovery', lambda: core.discover([ip], 2), done)

    # ------------------------------------------------------------------ ELEGOO cloud integration
    def is_cloud_selected(self):
        return isinstance(self.selected, str) and self.selected.startswith(CLOUD_PREFIX)

    def cloud_serial(self):
        """Cloud serial of the selected dashboard printer: a Cloud-mode entry, or a LAN printer whose
        MainboardID matches a printer on the signed-in account."""
        if self.is_cloud_selected():
            return self.selected[len(CLOUD_PREFIX):]
        if self.selected and self.cloud.signed_in and self.selected in self.cloud.serials():
            return self.selected
        return None

    def lan_printing(self):
        state = self.states.get(self.selected, {}) if not self.is_cloud_selected() else {}
        return bool(state.get('online') and core.machine_status(state.get('status', {})) == 'Printing')

    def open_cloud(self):
        """Sidebar button: sign-in popup when signed out, account popup when signed in."""
        from resinlink_cloud_ui import AccountDialog, SignInDialog
        if self.cloud.signed_in:
            AccountDialog(self.cloud, self).exec()
            return True
        return SignInDialog(self.cloud, self).exec() == QDialog.DialogCode.Accepted

    def open_pair(self):
        """Cloud mode: bind a printer to the account with its PIN. Signs in first when needed."""
        from resinlink_cloud_ui import PairPrinterDialog
        if not self.cloud.signed_in and (self.offline or not self.open_cloud() or not self.cloud.signed_in):
            return None
        dialog = PairPrinterDialog(self.cloud, list(self.printers.values()), self)
        dialog.exec()
        return dialog

    def set_list_mode(self, mode, ask=True):
        if mode not in ('local', 'cloud'):
            mode = 'local'
        if mode == 'cloud' and ask and not self.cloud.signed_in and not self.offline:
            if not self.open_cloud() and not self.cloud.signed_in:
                mode = 'local'
        self.list_mode = mode
        for b, m in ((self.local_mode_button, 'local'), (self.cloud_mode_button, 'cloud')):
            b.blockSignals(True)
            b.setChecked(m == mode)
            b.blockSignals(False)
        if self.settings.get('printer_list_mode') != mode:
            self.settings['printer_list_mode'] = mode
            self.save_settings()
        self.scan_button.setText('Discover' if mode == 'local' else 'Refresh')
        self.scan_button.setEnabled(True)
        self.add_ip_button.setVisible(mode == 'local')
        self.pair_button.setVisible(mode == 'cloud')
        self.network_hint.setText('Discover printers on your network, or add one by IP.' if mode == 'local' else
                                  'Printers bound to your ELEGOO account. Status and controls come over the cloud.'
                                  if self.cloud.signed_in else 'Sign in to ELEGOO cloud to list your account printers.')
        if (mode == 'cloud') != self.is_cloud_selected() and self.selected is not None:
            self.clear_selection()
        self.refresh_printer_list()
        if self.selected is None and self.device_list.count():
            self.device_list.setCurrentRow(0)

    def scan_or_refresh(self):
        if self.list_mode == 'cloud':
            if self.cloud.signed_in:
                self.cloud.load_printers()
            else:
                self.open_cloud()
        else:
            self.scan()

    def clear_selection(self):
        self.stop_camera()
        self.selected = None
        self.files = []
        self.fill_remote()
        self.printer_title.setText('Your printer workspace')
        self.printer_subtitle.setText('Discover a printer to browse files and see its status.')
        self.render_status()
        self.update_actions()
        self.cloud_section.update_view()

    def on_cloud_printers(self):
        if self.list_mode == 'cloud':
            if self.is_cloud_selected() and not self.cloud.find(self.cloud_serial()):
                self.clear_selection()
            self.network_hint.setText('Printers bound to your ELEGOO account. Status and controls come over the cloud.'
                                      if self.cloud.signed_in else 'Sign in to ELEGOO cloud to list your account printers.')
        self.refresh_printer_list()
        if self.list_mode == 'cloud' and self.selected is None and self.device_list.count():
            self.device_list.setCurrentRow(0)
        serial = self.cloud_serial()
        if serial:
            self.cloud.want(serial)
        self.cloud_section.update_view()

    def on_cloud_account(self):
        signed = self.cloud.signed_in
        self.cloud_button.setToolTip(('Signed in to ELEGOO cloud as ' + (self.cloud.email or 'your account')) if signed else
                                     'Sign in to ELEGOO cloud for Z, light, exposure and rename controls (internet required).')
        self.cloud_button.setText('ELEGOO cloud account' if signed else 'Cloud control (ELEGOO)')
        if not signed and self.list_mode == 'cloud':
            self.on_cloud_printers()

    def on_cloud_state(self, state, text):
        if self.list_mode == 'cloud':
            self.refresh_printer_list()
        if self.is_cloud_selected():
            self.render_status()
            self.update_actions()
            if state == 'connected' and not self.files:
                self.refresh_files()

    def on_cloud_status(self):
        if self.is_cloud_selected():
            self.render_status()
            self.update_actions()

    def render_cloud_status(self):
        serial = self.cloud_serial()
        connected = self.cloud.connected and self.cloud.serial == serial
        if not connected:
            self.state_label.setText('Cloud · ' + {'connecting': 'connecting', 'offline': 'offline',
                                                   'kicked': 'paused'}.get(self.cloud.state, 'not connected'))
            self.connection_label.setText(self.cloud.state_text or 'Waiting for the ELEGOO cloud connection…')
            self.print_progress.setValue(0)
            self.job_label.setText('Waiting for printer')
            self.layer_label.setText('Layers —')
            self.time_label.setText('Elapsed —   ·   Remaining —')
            self.temp_label.setText('Tank —   ·   UV LED —')
            self.memory_label.setText('Storage —   ·   Release film —')
            return
        s, device = self.cloud.status, self.cloud.device
        printing = bool(s.get('printing'))
        self.state_label.setText('Printing' if printing else 'Idle')
        self.job_label.setText((s.get('file') or 'Print in progress').rsplit('/', 1)[-1] if printing else 'No active print')
        self.print_progress.setValue(int(100 * s.get('layer', 0) / s['layers']) if printing and s.get('layers') else 0)
        self.layer_label.setText(f"Layer {s.get('layer', 0):,} / {s.get('layers', 0):,}  ·  exposure {s.get('normal_exposure_s', 0):.3f} s"
                                 if printing else 'Printer is idle')
        self.time_label.setText(print_times(self.cloud.job, printing))
        nested = device.get('status')
        tank, uv = temperatures(device, nested if isinstance(nested, dict) else {}, self.cloud.job)
        local = self.states.get(serial, {})
        if local.get('online') and local.get('status_at') is not None and time.monotonic() - local['status_at'] < 15:
            lan_tank, lan_uv = temperatures(local.get('status', {}))
            if tank == '—' and lan_tank != '—':
                tank = lan_tank + ' (LAN)'
            if uv == '—' and lan_uv != '—':
                uv = lan_uv + ' (LAN)'
        self.temp_label.setText(f'Tank {tank}   ·   UV LED {uv}' if (tank, uv) != ('—', '—')
                                else 'Temperatures unavailable over cloud')
        film, memory = s.get('release_film'), device.get('RemainingMemory')
        parts = []
        if isinstance(memory, int):
            parts.append('Free storage ' + human_size(memory))
        if isinstance(film, int):
            parts.append(f'Release film {film:,}' + (f" / {s['release_film_max']:,}" if s.get('release_film_max') else '') + ' cycles')
        self.memory_label.setText('   ·   '.join(parts) or 'Storage —')
        self.connection_label.setText(f"Connected through ELEGOO cloud  ·  Firmware {s.get('firmware') or '—'}  ·  Status every 5 seconds")

    def cloud_update_actions(self):
        serial = self.cloud_serial()
        connected = self.cloud.connected and self.cloud.serial == serial
        printing = self.cloud.printing()
        remote = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        for b in (self.upload_button, self.upload_print_button, self.download_button, self.relay_button,
                  self.camera_settings_button, self.print_settings_button):
            b.setEnabled(False)
        self.start_print_button.setEnabled(connected and not printing and len(remote) == 1)
        self.delete_button.setEnabled(connected and not printing and bool(remote))
        self.history_button.setEnabled(connected)
        for b in (self.pause_button, self.resume_button, self.stop_button):
            b.setEnabled(connected and printing)
        self.refresh_button.setEnabled(connected and 'files' not in self.cloud.pending)
        self.delete_button.setToolTip('Delete selected printer files over ELEGOO cloud after confirmation.')

    def cloud_refresh_files(self):
        path = '/usb' if self.current_volume() == 'usb' else '/local'
        serial = self.cloud_serial()
        self.file_summary.setText('Reading printer files over ELEGOO cloud…')
        def done(items):
            if self.cloud_serial() != serial:
                return
            self.files = [{'name': str(i.get('Name', '')).rsplit('/', 1)[-1], 'size': None, 'is_dir': False,
                           'cloud_path': i.get('Name'), 'volume': 'usb' if path == '/usb' else 'internal',
                           'layer_height': i.get('LayerHeight'), 'ticks': i.get('TotalTicks')} for i in items if i.get('Name')]
            self.fill_remote()
            self.file_summary.setText(f'{len(self.files)} slices  ·  {path}  ·  via ELEGOO cloud')
            self.update_actions()
        def failed(error):
            self.file_summary.setText('Cloud file list failed: ' + str(error))
            self.update_actions()
        if not (self.cloud.connected and self.cloud.serial == serial):
            self.file_summary.setText('Waiting for the ELEGOO cloud connection…')
            return
        self.cloud.list_files(path, done, failed)

    def cloud_print_selected(self):
        files = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        if len(files) != 1 or self.cloud.printing():
            return
        from resinlink_cloud_ui import confirm
        import resinlink_cloud as cloud
        try:
            message = cloud.start_print(files[0]['cloud_path'], 0, self.cloud.model())
        except ValueError as error:
            QMessageBox.warning(self, 'Print', str(error))
            return
        if confirm(self, 'Start print', f"Start printing {files[0]['name']} over ELEGOO cloud now?\n\n"
                   'Check resin level, vat and build plate first.'):
            self.cloud.request('start-print', message)

    def cloud_delete_selected(self):
        files = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        from resinlink_cloud_ui import confirm
        import resinlink_cloud as cloud
        try:
            message = cloud.delete_files([f['cloud_path'] for f in files], self.cloud.model())
        except ValueError as error:
            QMessageBox.warning(self, 'Delete', str(error))
            return
        names = '\n'.join(f['name'] for f in files[:8]) + (f'\n…and {len(files)-8} more' if len(files) > 8 else '')
        if confirm(self, 'Delete printer files?', f'Permanently delete {len(files)} file(s) from the printer over ELEGOO cloud?\n\n{names}'):
            self.cloud.request('delete', message, lambda reply: QTimer.singleShot(1200, self.refresh_files))

    def cloud_print_action(self, action):
        from resinlink_cloud_ui import confirm
        import resinlink_cloud as cloud
        if action == 'stop' and not confirm(self, 'Stop print?', 'Stop the current print over ELEGOO cloud? It cannot be resumed.'):
            return
        self.cloud.request('print-action', cloud.print_action(action, self.cloud.model()))

    def cloud_file_info(self):
        files = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        if len(files) != 1:
            return
        import resinlink_cloud as cloud
        def done(reply):
            d = reply['Data']
            QMessageBox.information(self, 'File info', f"{d.get('Name', files[0]['name'])}\n{d.get('TotalLayer', '?')} layers · "
                                    f"{float(d.get('LayerHeight') or 0):.3f} mm · {(d.get('FileSize') or 0) / 1e6:.1f} MB · "
                                    f"resin {d.get('ResinName') or '—'}")
        self.statusBar().showMessage('Reading file info over ELEGOO cloud (can take 10+ seconds)…')
        self.cloud.request('file-info', cloud.file_info(files[0]['cloud_path'], self.cloud.model()), done)

    def cloud_remote_menu(self):
        menu = QMenu(self)
        action = menu.addAction('Print…', self.cloud_print_selected)
        action.setEnabled(self.start_print_button.isEnabled())
        action = menu.addAction('File info', self.cloud_file_info)
        action.setEnabled(self.start_print_button.isEnabled() or self.delete_button.isEnabled())
        menu.addSeparator()
        action = menu.addAction('Delete…', self.cloud_delete_selected)
        action.setEnabled(self.delete_button.isEnabled())
        return menu

    def connection_settings(self):
        p = self.current_printer()
        if not p:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Printer connection settings')
        dialog.setMinimumWidth(540)
        layout = QFormLayout(dialog)
        layout.addRow('Model', label(p.model))
        layout.addRow('Firmware', label(p.firmware))
        name = QLineEdit(p.name)
        path = QLineEdit(p.storage)
        path.setPlaceholderText('/media/…/ (verified storage folder)')
        usb = QLineEdit(core.volume_root(p, 'usb'))
        layout.addRow('Display name (this PC)', name)
        layout.addRow('HTTP download folder', path)
        layout.addRow('USB storage folder', usb)
        note = label('Automatic downloads are configured for Saturn 4 Ultra 16K. For another model, enter only a storage folder you have verified. Leave blank for inventory/status access.', 'muted')
        note.setWordWrap(True)
        layout.addRow(note)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        controls.accepted.connect(dialog.accept)
        controls.rejected.connect(dialog.reject)
        layout.addRow(controls)
        if dialog.exec():
            try:
                p.storage = core.storage_path(path.text().strip())
                p.usb_storage = core.storage_path(usb.text().strip())
                p.name = name.text().strip() or p.model
                self.save_settings()
                self.refresh_printer_list()
                self.printer_title.setText(p.name)
                self.refresh_files()
            except ValueError as exc:
                QMessageBox.warning(self, 'Invalid setting', str(exc))

    def current_printer(self):
        return self.printers.get(self.selected)

    def current_volume(self):
        return self.storage_selector.currentData() if hasattr(self, 'storage_selector') else 'internal'

    def file_task_key(self):
        return f'files:{self.selected}:{self.current_volume()}:{self.remote_directory}'

    def storage_changed(self, index=0):
        self.remote_directory = ''
        self.files = []
        self.fill_remote()
        self.up_button.setEnabled(False)
        self.refresh_files()

    def remote_open(self, item):
        entry = self.remote_table.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
        if entry.get('is_dir'):
            self.remote_directory = core.relative_dir(self.remote_directory + entry['name'])
            self.up_button.setEnabled(True)
            self.files = []
            self.fill_remote()
            self.refresh_files()

    def remote_up(self):
        parts = self.remote_directory.rstrip('/').split('/')
        self.remote_directory = '/'.join(parts[:-1])
        if self.remote_directory:
            self.remote_directory += '/'
        self.up_button.setEnabled(bool(self.remote_directory))
        self.files = []
        self.fill_remote()
        self.refresh_files()

    def remote_context_menu(self, point):
        menu = self.build_remote_menu(point)
        if menu is not None:
            menu.exec(self.remote_table.viewport().mapToGlobal(point))

    def build_remote_menu(self, point):
        item = self.remote_table.itemAt(point)
        if not item:
            return
        if not item.isSelected():
            self.remote_table.clearSelection()
            self.remote_table.selectRow(item.row())
        if self.is_cloud_selected():
            return self.cloud_remote_menu()
        menu = QMenu(self)
        selected = self.selected_data(self.remote_table)
        if len(selected) == 1 and selected[0].get('is_dir'):
            menu.addAction('Open folder', lambda: self.remote_open(item))
        else:
            action = menu.addAction('Download to PC…', self.download_selected)
            action.setEnabled(self.download_button.isEnabled())
            action=menu.addAction('Print…',self.print_selected_remote)
            action.setEnabled(self.start_print_button.isEnabled())
            action = menu.addAction('Send to another printer…', self.relay_selected)
            action.setEnabled(self.relay_button.isEnabled())
            action = menu.addAction('Rename…', self.rename_selected_remote)
            p = self.current_printer()
            idle = core.machine_status(self.states.get(self.selected, {}).get('status', {})) == 'Idle'
            action.setEnabled(bool(p and idle and len(selected) == 1 and not selected[0].get('is_dir')))
            menu.addSeparator()
            destination = 'usb' if self.current_volume() == 'internal' else 'internal'
            title = 'USB' if destination == 'usb' else 'Internal'
            p = self.current_printer()
            idle = core.machine_status(self.states.get(self.selected, {}).get('status', {})) == 'Idle'
            allowed = bool(p and idle and selected and all(f.get('downloadable') and not f.get('is_dir') for f in selected))
            for move in (False, True):
                text = ('Move' if move else 'Copy') + f' to {title}…'
                action = menu.addAction(text, lambda checked=False, target=destination, moving=move: self.storage_transfer(target, moving))
                action.setEnabled(allowed)
            menu.addSeparator()
            action = menu.addAction('Delete…', self.delete_selected)
            action.setEnabled(self.delete_button.isEnabled())
        return menu

    def ensure_console_credentials(self, printer):
        if printer.board in self.console_credentials:
            return True
        dialog = QDialog(self)
        dialog.setWindowTitle('Printer console login')
        dialog.setMinimumWidth(480)
        form = QFormLayout(dialog)
        notice = label('This operation writes to USB or a nested printer folder and requires the printer’s console login. Credentials stay in memory until the app closes. The console connection is unencrypted on your LAN.', 'muted')
        notice.setWordWrap(True)
        form.addRow(notice)
        form.addRow('Printer', label(f'{printer.name} · {printer.ip}'))
        username = QLineEdit('root')
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('Username', username)
        form.addRow('Password', password)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        controls.accepted.connect(dialog.accept)
        controls.rejected.connect(dialog.reject)
        form.addRow(controls)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        self.console_credentials[printer.board] = (username.text().strip(), password.text())
        return True

    def storage_transfer(self, destination_volume, move=False):
        p = self.current_printer()
        entries = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        if not p or not entries:
            return
        if move:
            reply = QMessageBox.question(self, 'Move selected slices?',
                f'Move {len(entries)} file(s) to the root of {"USB" if destination_volume == "usb" else "Internal"}?\n\nEach source is deleted only after the destination contents are verified. Existing destination files are preserved.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
            if reply != QMessageBox.StandardButton.Yes:
                return
        if destination_volume == 'usb' and not self.ensure_console_credentials(p):
            return
        for entry in entries:
            self.transfers.add('Move storage' if move else 'Copy storage', entry['name'],
                f'{p.name} · {self.current_volume()}', f'{p.name} · {destination_volume}',
                printer=p.serializable(), file=entry, destination_volume=destination_volume)
        self.notify_queued(len(entries))

    def toggle_transfer_details(self):
        visible = not self.transfer_details.isVisible()
        self.transfer_details.setVisible(visible)
        self.details_button.setText('Hide details' if visible else 'Details')

    def local_context_menu(self, point):
        item=self.local_table.itemAt(point)
        if not item:return
        if not item.isSelected():
            self.local_table.clearSelection();self.local_table.selectRow(item.row())
        self.clear_hover()
        menu=QMenu(self)
        action=menu.addAction('Upload to selected printer',self.upload_selected)
        action.setEnabled(self.upload_button.isEnabled())
        action=menu.addAction('Upload & print…',self.print_selected_local)
        action.setEnabled(self.upload_print_button.isEnabled())
        action=menu.addAction('Rename…',self.rename_selected_local)
        action.setEnabled(len(self.selected_data(self.local_table))==1)
        action=menu.addAction('Edit file settings…',self.edit_selected_slice)
        action.setEnabled(self.edit_slice_button.isEnabled())
        menu.exec(self.local_table.viewport().mapToGlobal(point))

    def edit_selected_slice(self):
        selected=self.selected_data(self.local_table)
        if len(selected)!=1:return
        path=Path(selected[0])
        self.statusBar().showMessage('Reading settings from '+path.name+'…')
        self.task('slice-read:'+str(path),lambda:inspect_slice(path),self.show_slice_editor)

    def show_slice_editor(self,info):
        source=Path(info['path'])
        dialog=QDialog(self);dialog.setWindowTitle('Edit slice file settings');dialog.setMinimumWidth(700)
        form=QFormLayout(dialog)
        form.addRow('File',label(source.name))
        form.addRow('Format',label('CTB v5 · '+str(int(info['values']['LayerCount']))+' layers'))
        note=label('Edit values directly. Changed settings are selected automatically; uncheck a setting to leave it unchanged. Save a new copy and upload it as a new job. This does not change the currently loaded print.','muted')
        note.setWordWrap(True);form.addRow(note)
        fields={}
        for key,(title,low,high,integer) in SLICE_FIELDS.items():
            value=info['values'].get(key)
            available=value is not None and info['values'].get('CanUse'+key)
            row=QWidget();layout=QHBoxLayout(row);layout.setContentsMargins(0,0,0,0)
            check=QCheckBox(title);check.setEnabled(bool(available))
            editor=QSpinBox() if integer else QDoubleSpinBox()
            if not integer:editor.setDecimals(2)
            editor.setRange(low,high);editor.setEnabled(bool(available))
            editor.setKeyboardTracking(False)
            current='Unavailable' if value is None else f'Stored: {value:g}'
            layer_range=info['layer_values'].get(key)
            initial=value
            if layer_range:
                lo,hi=layer_range
                current=f'Layers: {lo:g} (header {value:g})' if abs(lo-hi)<.005 else f'Layers vary: {lo:g}–{hi:g} (header {value:g})'
                if abs(lo-hi)<.005:initial=lo
            if initial is not None:editor.setValue(initial)
            editor.valueChanged.connect(lambda value,c=check:c.setChecked(True))
            check.setToolTip('Include this setting in the saved copy. Editing the value selects it automatically.')
            layout.addWidget(check);layout.addWidget(editor);layout.addWidget(label(current,'muted'))
            form.addRow(row);fields[key]=(check,editor)
        behavior=label('Exposure or layer-count edits rebuild bottom, transition and normal exposure values. Rest edits replace that group’s per-layer rest values. Existing images, Z positions and unselected layer fields are preserved.','muted')
        behavior.setWordWrap(True);form.addRow(behavior)
        result_label=label('Choose a new filename when saving.','muted');result_label.setWordWrap(True)
        form.addRow(result_label)
        controls=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        save=controls.button(QDialogButtonBox.StandardButton.Save);save.setText('Save modified copy…')
        controls.rejected.connect(dialog.reject)
        def write_copy():
            for check,editor in fields.values():editor.interpretText()
            changes={key:editor.value() for key,(check,editor) in fields.items() if check.isChecked()}
            if not changes:result_label.setText('Select at least one setting.');return
            from resinlink_slice import validate_changes
            try:changes=validate_changes(changes,info)
            except ValueError as exc:result_label.setText(str(exc));return
            target,_=QFileDialog.getSaveFileName(dialog,'Save modified slice copy',str(source.with_name(source.stem+' - edited.ctb')),'CTB slice (*.ctb)')
            if not target:return
            if Path(target).exists():
                result_label.setText('Choose a new filename. Existing files are never overwritten.');return
            save.setEnabled(False);result_label.setText('Saving and verifying the modified copy…')
            def work():
                try:return {'result':save_modified_slice(info,changes,target)}
                except Exception as exc:return {'error':str(exc)}
            def finished(outcome):
                save.setEnabled(True)
                if outcome.get('error'):result_label.setText(outcome['error']);return
                result=outcome['result'];dialog.accept()
                self.local_folder=Path(result['path']).parent;self.save_settings();self.load_local()
                for row in range(self.local_table.rowCount()):
                    item=self.local_table.item(row,0)
                    if Path(item.data(Qt.ItemDataRole.UserRole))==Path(result['path']):self.local_table.selectRow(row);break
                self.statusBar().showMessage(result['status']+' Use Upload or Upload & print when ready.',20000)
            self.task('slice-write:'+str(source),work,finished)
        save.clicked.connect(write_copy);form.addRow(controls);dialog.exec()

    def ask_new_name(self, old):
        new,ok=QInputDialog.getText(self,'Rename slice','New filename (keep the extension):',text=old)
        if not ok or new==old:return None
        core.slice_name(new)
        if Path(new).suffix.lower()!=Path(old).suffix.lower():
            raise ValueError('Keep the same sliced-file extension.')
        return new

    def rename_selected_local(self):
        selected=self.selected_data(self.local_table)
        if len(selected)!=1:return
        try:
            path=Path(selected[0]);new=self.ask_new_name(path.name)
            if new:
                rename_local(path,new)
                self.clear_hover();self.load_local()
                self.statusBar().showMessage(f'Renamed PC file to {new}')
        except (OSError,ValueError) as exc:
            QMessageBox.warning(self,'Rename failed',str(exc))

    def rename_selected_remote(self):
        selected=self.selected_data(self.remote_table)
        p=self.current_printer()
        if not p or len(selected)!=1 or selected[0].get('is_dir'):return
        entry=selected[0]
        try:new=self.ask_new_name(entry['name'])
        except ValueError as exc:
            QMessageBox.warning(self,'Invalid filename',str(exc));return
        if not new:return
        if (entry.get('volume','internal')!='internal' or entry.get('directory')) and not self.ensure_console_credentials(p):
            return
        self.clear_hover()
        self.transfers.add('Rename',entry['name'],p.name,new,printer=p.serializable(),file=entry,new_name=new)
        self.notify_queued(1)

    def show_print_history(self):
        if self.is_cloud_selected():
            from resinlink_cloud_ui import CloudHistoryDialog
            CloudHistoryDialog(self.cloud, self).exec()
            return
        p=self.current_printer()
        if not p:return
        cache=self.data_dir/'history'/(uuid.uuid5(uuid.NAMESPACE_OID,p.board).hex+'.json')
        dialog=QDialog(self);dialog.setWindowTitle('Print history · '+p.name);dialog.resize(940,620)
        layout=QVBoxLayout(dialog)
        toolbar=QHBoxLayout();search=QLineEdit();search.setPlaceholderText('Search previous jobs…')
        toolbar.addWidget(search,1);refresh=QPushButton('Refresh history');toolbar.addWidget(refresh);layout.addLayout(toolbar)
        notice=label('Reading history…','muted');notice.setWordWrap(True);layout.addWidget(notice)
        table=file_table(['Job','Started','Result','Layers'])
        table.history_printer=p
        self.preview_tables.append(table)
        table.setMouseTracking(True);table.viewport().setMouseTracking(True)
        table.installEventFilter(self);table.viewport().installEventFilter(self)
        def detach_preview(*args):
            self.clear_hover()
            if table in self.preview_tables:self.preview_tables.remove(table)
            table.removeEventFilter(self);table.viewport().removeEventFilter(self)
        dialog.finished.connect(detach_preview)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(table,1)
        detail=label('Select a historical job.','muted');detail.setWordWrap(True)
        detail.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(detail)
        foot=QHBoxLayout();find=button('Find file',lambda:resolve(False));reprint=button('Print again…',lambda:resolve(True),'primary')
        close=button('Close',dialog.reject)
        for control in (find,reprint):control.setEnabled(False);foot.addWidget(control)
        foot.addStretch();foot.addWidget(close);layout.addLayout(foot)
        def selected():
            rows=self.selected_data(table)
            return rows[0] if rows else None
        def show_detail():
            row=selected();find.setEnabled(bool(row));reprint.setEnabled(bool(row))
            if not row:detail.setText('Select a historical job.');return
            info=row.get('slice',{})
            text=row.get('original_path') or row['name']
            normal=info.get('normal_layer_exposure_time');bottom=info.get('bottom_layer_exposure_time')
            if isinstance(normal,(int,float)) and isinstance(bottom,(int,float)):
                text+=f'\nRecorded exposure: normal {normal/1000:g} s · bottom {bottom/1000:g} s'
            text+='\nReprinting uses the file currently in printer storage; historical touchscreen changes are not restored.'
            detail.setText(text)
        def fill(data):
            self.clear_hover()
            table.setSortingEnabled(False);table.blockSignals(True);table.setRowCount(len(data['rows']))
            for index,row in enumerate(data['rows']):
                item=QTableWidgetItem(row['name']);item.setData(Qt.ItemDataRole.UserRole,row)
                item.setToolTip(row.get('original_path',''));table.setItem(index,0,item)
                started=row.get('started',0)
                try:date=datetime.fromtimestamp(started).strftime('%Y-%m-%d %H:%M') if started else 'Unknown'
                except (ValueError,OverflowError,OSError):date='Unknown'
                table.setItem(index,1,NumberItem(date,started))
                table.setItem(index,2,QTableWidgetItem(row.get('status','Other')))
                table.setItem(index,3,QTableWidgetItem(f'{row.get("printed_layers",0)} / {row.get("total_layers",0)}'))
            table.blockSignals(False);table.setSortingEnabled(True);table.sortItems(1,Qt.SortOrder.DescendingOrder)
            self.filter_table(table,search.text());show_detail()
            updated=data.get('updated')
            stamp=datetime.fromtimestamp(updated).strftime('%Y-%m-%d %H:%M') if updated else 'not refreshed'
            notice.setText(f'{len(data["rows"])} jobs · {p.name} · Last refreshed {stamp}')
        def load():
            refresh.setEnabled(False);notice.setText('Reading printer history…')
            def work():
                try:return {'data':fetch_history(p,cache)}
                except Exception as exc:return {'error':str(exc)}
            def done(result):
                if not dialog.isVisible():return
                refresh.setEnabled(True)
                if 'error' in result:
                    notice.setText('Cannot refresh history: '+result['error']+' Saved history remains available.');return
                fill(result['data'])
            self.task('history-read:'+uuid.uuid4().hex,work,done)
        def resolve(print_again):
            row=selected()
            if not row:return
            find.setEnabled(False);reprint.setEnabled(False);notice.setText('Locating the current file on '+p.name+'…')
            def work():
                try:return {'entry':locate_history_file(p,row)}
                except Exception as exc:return {'error':str(exc)}
            def done(result):
                if not dialog.isVisible():return
                show_detail()
                if result.get('error'):notice.setText(result['error']);return
                entry=result['entry']
                if print_again:
                    if entry.get('volume','internal')=='internal' and entry.get('directory'):
                        notice.setText('Use Find file, download this nested file, then Upload & print from the PC pane.');return
                    source='USB' if entry.get('volume')=='usb' else 'Internal'
                    if not self.confirm_print(p,entry['name'],source,
                        'This uses the current stored file. Settings or contents may differ from the historical job.'):return
                    self.transfers.add('Print',entry['name'],source,p.name,printer=p.serializable(),file=entry)
                    self.notify_queued(1);dialog.accept();return
                if self.selected!=p.board:
                    notice.setText('Selected printer changed. Close and reopen history.');return
                self.storage_selector.blockSignals(True)
                self.storage_selector.setCurrentIndex(self.storage_selector.findData(entry.get('volume','internal')))
                self.storage_selector.blockSignals(False)
                self.remote_directory=entry.get('directory','')
                self.files=[entry];self.remote_search.clear();self.fill_remote();self.remote_table.selectRow(0)
                self.up_button.setEnabled(bool(self.remote_directory))
                self.file_summary.setText('Historical file located · '+(self.remote_directory or '/'))
                dialog.accept()
            self.task('history-find:'+uuid.uuid4().hex,work,done)
        table.itemSelectionChanged.connect(show_detail)
        table.itemDoubleClicked.connect(lambda *args:resolve(False))
        def filter_history(text):
            self.clear_hover();self.filter_table(table,text);show_detail()
        search.textChanged.connect(filter_history)
        refresh.clicked.connect(load)
        fill(read_cache(cache,p.board))
        if not self.offline:QTimer.singleShot(0,load)
        dialog.exec()

    def confirm_print(self,printer,name,source,note=''):
        message=f'Printer: {printer.name} ({printer.ip})\nFile: {name}\nSource: {source}\n\nStart this print from the first layer?'
        if source!='Internal':message+='\nThe file will be prepared in Internal storage first.'
        if note:message+='\n\n'+note
        return QMessageBox.question(self,'Start print?',message,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                                    QMessageBox.StandardButton.Cancel)==QMessageBox.StandardButton.Yes

    def print_selected_local(self):
        paths=self.selected_data(self.local_table);p=self.current_printer()
        if not p or len(paths)!=1:return
        path=Path(paths[0])
        if not self.confirm_print(p,path.name,'This PC'):return
        self.transfers.add('Upload & print',path.name,'This PC',p.name,printer=p.serializable(),path=str(path))
        self.notify_queued(1);self.update_actions()

    def print_selected_remote(self):
        if self.is_cloud_selected():
            return self.cloud_print_selected()
        files=self.selected_data(self.remote_table);p=self.current_printer()
        if not p or len(files)!=1 or files[0].get('is_dir'):return
        entry=files[0]
        source='USB' if entry.get('volume')=='usb' else 'Internal'
        if not self.confirm_print(p,entry['name'],source):return
        self.transfers.add('Print',entry['name'],source,p.name,printer=p.serializable(),file=entry)
        self.notify_queued(1);self.update_actions()

    def current_print_action(self,action):
        if self.is_cloud_selected():
            return self.cloud_print_action(action)
        p=self.current_printer()
        if not p:return
        info=self.states.get(p.board,{}).get('status',{}).get('PrintInfo',{})
        confirmed=False
        if action=='stop':
            message=f'Stop the current print on {p.name} ({p.ip})?\n\n{info.get("Filename","Current job")}'
            confirmed=QMessageBox.question(self,'Stop print?',message,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                                           QMessageBox.StandardButton.Cancel)==QMessageBox.StandardButton.Yes
            if not confirmed:return
        def done(result):
            self.statusBar().showMessage(result['status'])
            self.update_actions()
        self.task('print-control:'+p.board,lambda:control_print(p,action,confirmed=confirmed,expected_task=info.get('TaskId')),done)
        self.update_actions()

    def print_settings(self):
        p=self.current_printer()
        if not p:return
        state=self.states.get(p.board,{})
        status=state.get('status',{})
        idle=state.get('online') and core.machine_status(status)=='Idle'
        info=status.get('PrintInfo',{})
        expected_task=info.get('TaskId')
        current=status.get('CurrentStatus',[])
        codes=current if isinstance(current,list) else [current]
        active=bool(state.get('online') and 1 in codes and expected_task and info.get('Status') is not None and info.get('Status') not in (7,8,9))
        dialog=QDialog(self);dialog.setWindowTitle('Print settings');dialog.setMinimumWidth(540)
        form=QFormLayout(dialog)
        form.addRow('Printer',label(f'{p.name} · {p.ip}'))
        form.addRow('Firmware',label(p.firmware))
        timelapse=QCheckBox('Record a timelapse for subsequent prints')
        value=status.get('TimeLapseStatus')
        timelapse.setChecked(value==1)
        timelapse.setEnabled(bool(idle and value in (0,1)))
        form.addRow('Timelapse',timelapse)
        target=status.get('TempTargetTank')
        form.addRow('Tank target',label((f'{target} °C' if target is not None else 'Unknown')+' · adjust on touchscreen','muted'))
        form.addRow('Speed / heater',label('No mapped remote setter; use touchscreen','muted'))
        if self.experimental_parameters:
            note=label('Experimental exposure and layer parameters: the firmware contains a legacy handler, but its LAN route is unverified. Only values explicitly reported by the printer are shown as current. Unknown fields need a touchscreen check. Check the touchscreen after each test.','muted')
            note.setWordWrap(True);form.addRow(note)
            form.addRow('Active job',label(str(info.get('Filename') or expected_task) if active else 'No active job. Send and start a print first.'))
            optin=QCheckBox('Enable experimental adjustments for this job')
            optin.setEnabled(active and self.experimental_parameters)
            form.addRow(optin)
            fields={}
            live_values=reported_parameters(state)
            for key,(title,low,high,integer) in PARAMETERS.items():
                row=QWidget(); layout=QHBoxLayout(row);layout.setContentsMargins(0,0,0,0)
                selected=QCheckBox(title)
                editor=QSpinBox() if integer else QDoubleSpinBox()
                if not integer:editor.setDecimals(3)
                editor.setRange(low-1,high);editor.setSpecialValueText('Unknown — not reported');editor.setValue(live_values.get(key,low-1));editor.setEnabled(False)
                editor.setToolTip('Current printer-reported value' if key in live_values else 'Current value is unavailable. Enter a value explicitly to adjust it.')
                selected.setEnabled(False)
                selected.toggled.connect(lambda checked,e=editor:e.setEnabled(checked and optin.isChecked()))
                layout.addWidget(selected);layout.addWidget(editor);form.addRow(row)
                fields[key]=(selected,editor)
            send=QPushButton('Send experimental parameters…');send.setEnabled(False)
            result_label=label('No parameter test sent.','muted');result_label.setWordWrap(True)
            def enable_test(enabled):
                send.setEnabled(enabled)
                for selected,editor in fields.values():
                    selected.setEnabled(enabled);editor.setEnabled(enabled and selected.isChecked())
            optin.toggled.connect(enable_test)
            def send_test():
                payload={key:editor.value() for key,(selected,editor) in fields.items() if selected.isChecked()}
                if not payload:
                    result_label.setText('Select at least one parameter.');return
                try:
                    from resinlink_print import validate_parameters
                    validate_parameters(payload)
                except ValueError as exc:
                    result_label.setText(str(exc)+' Enter a value for each selected field.');return
                review='Printer: '+p.ip+'\nOnly these fields will be sent:\n'+json.dumps(payload,indent=2)+'\n\nLAN routing is unverified. Check the touchscreen after sending. Send once?'
                if QMessageBox.question(dialog,'Review experimental settings',review)!=QMessageBox.StandardButton.Yes:return
                send.setEnabled(False);optin.setEnabled(False)
                result_label.setText('Sending once; waiting for acknowledgement…')
                def finished(result):
                    send.setEnabled(True);optin.setEnabled(True)
                    result_label.setText(result['outcome']+'\nLog: '+str(self.data_dir/'parameter-tests.jsonl'))
                self.task('parameter-test:'+p.board,
                          lambda:test_parameters(p,payload,self.data_dir/'parameter-tests.jsonl',confirmed=True,expected_task=expected_task),finished)
            send.clicked.connect(send_test)
            refresh=QPushButton('Refresh current values')
            def refresh_values():
                refresh.setEnabled(False)
                def received(snapshot):
                    refresh.setEnabled(True)
                    now=snapshot.get('status',{}).get('PrintInfo',{}).get('TaskId')
                    if expected_task and now!=expected_task:
                        optin.setChecked(False);optin.setEnabled(False)
                        result_label.setText('Active job changed. Close and reopen settings.');return
                    values=reported_parameters(snapshot)
                    for key,(selected,editor) in fields.items():
                        if not selected.isChecked():
                            editor.setValue(values.get(key,PARAMETERS[key][1]-1))
                    result_label.setText('Refreshed current values.' if values else 'Printer did not report these values. Current settings remain unknown; check touchscreen.')
                self.task('parameter-read:'+p.board,lambda:core.status_snapshot(p),received)
            refresh.clicked.connect(refresh_values)
            form.addRow(refresh)
            form.addRow(send);form.addRow(result_label)
        else:
            form.addRow(label('Use Edit file settings to adjust a new slice copy.','muted'))
        controls=QDialogButtonBox(QDialogButtonBox.StandardButton.Apply|QDialogButtonBox.StandardButton.Close)
        apply=controls.button(QDialogButtonBox.StandardButton.Apply)
        apply.setEnabled(bool(idle and value in (0,1)))
        controls.rejected.connect(dialog.reject)
        def save():
            enabled=timelapse.isChecked();dialog.accept()
            if enabled==(value==1):return
            self.task('print-settings:'+p.board,lambda:set_timelapse(p,enabled),
                      lambda result:self.statusBar().showMessage(result['status']))
        apply.clicked.connect(save);form.addRow(controls);dialog.exec()

    def build_hover_preview(self):
        self.preview_timer=QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(350)
        self.preview_timer.timeout.connect(self.load_hover_preview)
        self.preview_popup=QFrame(self,Qt.WindowType.ToolTip)
        self.preview_popup.setStyleSheet('QFrame { background:#17231d; border:1px solid #698774; border-radius:6px; } QLabel { border:0; background:transparent; color:#edf6f0; }')
        layout=QVBoxLayout(self.preview_popup)
        layout.setContentsMargins(12,10,12,10)
        self.preview_name=QLabel()
        self.preview_name.setWordWrap(True)
        self.preview_name.setMaximumWidth(360)
        self.preview_picture=QLabel()
        self.preview_picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_picture.setMinimumSize(200,100)
        layout.addWidget(self.preview_name)
        layout.addWidget(self.preview_picture)
        self.preview_popup.hide()
        self.preview_tables=[self.local_table,self.remote_table]
        for table in self.preview_tables:
            table.setMouseTracking(True)
            table.viewport().setMouseTracking(True)
            table.viewport().installEventFilter(self)
            table.installEventFilter(self)

    def eventFilter(self,watched,event):
        if watched is getattr(self, 'camera_view', None):
            if event.type() == QEvent.Type.MouseButtonDblClick:
                self.open_camera_popup()
                return True
            if event.type() == QEvent.Type.Resize:
                QTimer.singleShot(0, self.fit_camera)
        if hasattr(self,'preview_popup'):
            for table in self.preview_tables:
                if table in (self.local_table,self.remote_table) and watched is table and event.type()==QEvent.Type.KeyPress and event.key()==Qt.Key.Key_F2:
                    self.rename_selected_local() if table is self.local_table else self.rename_selected_remote()
                    return True
                if watched is table.viewport():
                    if event.type()==QEvent.Type.MouseMove:
                        self.track_hover(table,event.position().toPoint())
                    elif event.type() in (QEvent.Type.Leave,QEvent.Type.Wheel,QEvent.Type.Hide,QEvent.Type.MouseButtonPress):
                        self.clear_hover()
                    elif event.type()==QEvent.Type.ToolTip:
                        return True
        return super().eventFilter(watched,event)

    def clear_hover(self):
        self.hover_target=None
        if hasattr(self,'preview_timer'):self.preview_timer.stop()
        if hasattr(self,'preview_popup'):self.preview_popup.hide()

    def track_hover(self,table,point):
        row=table.rowAt(point.y())
        if row<0:
            self.clear_hover();return
        data=table.item(row,0).data(Qt.ItemDataRole.UserRole)
        position=table.viewport().mapToGlobal(point)+QPoint(18,22)
        if hasattr(table,'history_printer'):
            if not isinstance(data,dict):self.clear_hover();return
            p=table.history_printer
            key=('history',p.board,p.ip,data['id'],data.get('thumbnail',''))
            target={'key':key,'name':data['name'],'printer':p,'history':dict(data),'position':position}
        elif table is self.local_table:
            try:
                path=Path(data);stat=path.stat()
            except OSError:
                self.clear_hover();return
            key=('pc',str(path),stat.st_size,stat.st_mtime_ns)
            entry=next((f for f in self.files if not f.get('is_dir') and f['name']==path.name and f.get('size')==stat.st_size),None)
            target={'key':key,'name':path.name,'path':path,'printer':self.current_printer(),'entry':entry,'position':position}
        else:
            if not data or data.get('is_dir'):
                self.clear_hover();return
            p=self.current_printer()
            if not p:return
            key=('printer',p.board,data.get('volume'),data.get('directory'),data['name'],data.get('size'),data.get('modified'))
            target={'key':key,'name':data['name'],'printer':p,'entry':dict(data),'position':position}
        if self.hover_target and self.hover_target['key']==key:
            self.hover_target['position']=position
            return
        self.preview_popup.hide()
        self.hover_target=target
        self.preview_timer.start()

    def load_hover_preview(self):
        if not self.hover_target:return
        target=dict(self.hover_target);key=target['key']
        cached=self.preview_cache.get(key)
        if cached:
            self.preview_cache.move_to_end(key)
            if not cached[1] or time.monotonic()-cached[2]<30:
                self.show_hover_preview(cached[0],cached[1]);return
        if key in self.preview_pending:return
        if not self.preview_slots.acquire(blocking=False):
            self.preview_timer.start(200);return
        self.preview_pending.add(key)
        self.show_hover_preview(None,'Loading preview…')
        def work():
            try:
                if 'history' in target:
                    result=history_preview(target['printer'],target['history'])
                elif 'path' in target:
                    result=local_preview(target['path'],target.get('printer'),target.get('entry'))
                else:
                    result=printer_preview(target['printer'],target['entry'])
                self.events.preview.emit(key,result,'')
            except Exception as exc:
                self.events.preview.emit(key,None,str(exc))
            finally:self.preview_slots.release()
        threading.Thread(target=work,daemon=True,name='slice-preview').start()

    def preview_ready(self,key,data,error):
        self.preview_pending.discard(key)
        self.preview_cache[key]=(data,error,time.monotonic())
        self.preview_cache.move_to_end(key)
        while len(self.preview_cache)>64:self.preview_cache.popitem(last=False)
        if self.hover_target and self.hover_target['key']==key:
            self.show_hover_preview(data,error)

    def show_hover_preview(self,data,error):
        if not self.hover_target:return
        self.preview_name.setText(self.hover_target['name'])
        if data:
            width,height,rgb=data
            image=QImage(rgb,width,height,width*3,QImage.Format.Format_RGB888).copy()
            pixmap=QPixmap.fromImage(image).scaled(360,270,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
            self.preview_picture.setPixmap(pixmap)
        else:
            self.preview_picture.clear()
            self.preview_picture.setText(error if error=='Loading preview…' else 'Preview unavailable')
            self.preview_picture.setToolTip(error)
        self.preview_popup.adjustSize()
        position=self.hover_target['position']
        screen=QApplication.screenAt(position) or QApplication.primaryScreen()
        bounds=screen.availableGeometry()
        position.setX(min(position.x(),bounds.right()-self.preview_popup.width()-8))
        position.setY(min(position.y(),bounds.bottom()-self.preview_popup.height()-8))
        self.preview_popup.move(position)
        self.preview_popup.show()

    def select_printer(self, item, previous=None):
        if not item:
            return
        board = item.data(Qt.ItemDataRole.UserRole)
        if self.selected == board:
            return
        self.stop_camera()
        self.selected = board
        self.remote_directory = ''
        self.up_button.setEnabled(False)
        self.files = []
        self.fill_remote()
        if self.is_cloud_selected():
            cp = self.cloud.find(self.cloud_serial())
            self.printer_title.setText(cp.name if cp else 'Cloud printer')
            self.printer_subtitle.setText(f'{cp.model if cp else ""}  /  via ELEGOO cloud  /  Serial {self.cloud_serial()}')
            self.cloud.want(self.cloud_serial())
            self.render_status()
            self.update_actions()
            self.cloud_section.update_view()
            self.refresh_files()
            return
        if self.cloud.signed_in and board in self.cloud.serials():
            self.cloud.want(board)
        self.cloud_section.update_view()
        p = self.current_printer()
        self.printer_title.setText(p.name)
        self.printer_subtitle.setText(f'{p.model}  /  {p.ip}  /  Firmware {p.firmware}')
        self.render_status()
        self.update_actions()
        if not self.offline:
            self.refresh_files()

    def refresh_files(self):
        if self.is_cloud_selected():
            self.cloud_refresh_files()
            return
        p = self.current_printer()
        if not p or self.offline:
            return
        self.refresh_button.setEnabled(False)
        self.file_summary.setText('Reading printer inventory…')
        board = p.board
        volume, directory = self.current_volume(), self.remote_directory
        def done(result):
            if (self.selected, self.current_volume(), self.remote_directory) != (board, volume, directory):
                return
            self.files, error = result
            self.fill_remote()
            known = [f['size'] for f in self.files if f['size'] is not None]
            summary = f'{sum(not f.get("is_dir") for f in self.files)} slices'
            summary += '  ·  ' + (directory or '/')
            if known:
                summary += '  ·  ' + human_size(sum(known))
            if not core.volume_root(p, volume):
                summary += '  ·  Set a verified download folder in Connection settings'
            elif error:
                summary += '  ·  HTTP download folder unavailable'
            self.file_summary.setText(summary)
            self.file_summary.setToolTip(error)
            self.statusBar().showMessage('Printer files refreshed')
        self.task(self.file_task_key(), lambda: core.list_files(p, volume, directory), done)

    def fill_remote(self):
        self.clear_hover()
        self.remote_table.setSortingEnabled(False)
        self.remote_table.setRowCount(len(self.files))
        for row, entry in enumerate(self.files):
            item = QTableWidgetItem(('▸ ' if entry.get('is_dir') else '') + entry['name'])
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.remote_table.setItem(row, 0, item)
            self.remote_table.setItem(row, 1, NumberItem('Folder' if entry.get('is_dir') else human_size(entry['size']), entry['size']))
        self.remote_table.setSortingEnabled(True)
        self.filter_remote()
        self.update_actions()

    def load_local(self):
        if not hasattr(self, 'local_folder'):
            return
        self.local_files = []
        try:
            if self.local_folder.exists():
                for entry in self.local_folder.iterdir():
                    if entry.is_file() and not entry.is_symlink() and entry.suffix.lower() in core.EXTENSIONS:
                        try:
                            core.slice_name(entry.name)
                            self.local_files.append((entry, entry.stat().st_size))
                        except (OSError, ValueError):
                            pass
        except OSError as exc:
            self.statusBar().showMessage(str(exc))
        self.local_files.sort(key=lambda item: item[0].name.casefold())
        self.local_path.setText(str(self.local_folder))
        self.local_table.setSortingEnabled(False)
        self.local_table.setRowCount(len(self.local_files))
        for row, (path, size) in enumerate(self.local_files):
            item = QTableWidgetItem(path.name)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self.local_table.setItem(row, 0, item)
            self.local_table.setItem(row, 1, NumberItem(human_size(size), size))
        self.local_table.setSortingEnabled(True)
        self.filter_local()

    def choose_local(self):
        folder = QFileDialog.getExistingDirectory(self, 'Choose PC slice folder', str(self.local_folder))
        if folder:
            self.local_folder = Path(folder)
            self.load_local()
            self.save_settings()

    def filter_table(self, table, value):
        for row in range(table.rowCount()):
            table.setRowHidden(row, value.casefold() not in table.item(row, 0).text().casefold())
        self.update_actions()

    def filter_local(self, value=None):
        self.filter_table(self.local_table, self.local_search.text())

    def filter_remote(self, value=None):
        self.filter_table(self.remote_table, self.remote_search.text())

    def selected_data(self, table):
        rows = sorted({index.row() for index in table.selectionModel().selectedRows() if not table.isRowHidden(index.row())})
        return [table.item(row, 0).data(Qt.ItemDataRole.UserRole) for row in rows]

    def update_actions(self):
        if not hasattr(self, 'delete_button'):
            return
        p = self.current_printer()
        state = self.states.get(self.selected, {})
        self.history_button.setEnabled(bool(p))
        online = bool(p and state.get('online'))
        status = state.get('status', {})
        idle = online and core.machine_status(status) == 'Idle'
        remote = self.selected_data(self.remote_table)
        local = self.selected_data(self.local_table)
        self.edit_slice_button.setEnabled(bool(len(local)==1 and Path(local[0]).suffix.lower()=='.ctb'))
        remote = [f for f in remote if not f.get('is_dir')]
        self.upload_button.setEnabled(bool(idle and p.resin and local and self.current_volume() == 'internal'))
        jobs=self.transfers.snapshot() if hasattr(self,'transfers') else []
        pending_work=any(j['status'] in {'Queued','Running'} and
            (j.get('payload',{}).get('printer',{}).get('board')==self.selected or
             j.get('payload',{}).get('destination',{}).get('board')==self.selected) for j in jobs)
        self.upload_print_button.setEnabled(bool(idle and p.resin and len(local)==1 and not pending_work))
        self.start_print_button.setEnabled(bool(idle and p.resin and len(remote)==1 and not pending_work and
            (remote[0].get('volume','internal')=='usb' or not remote[0].get('directory'))))
        current=status.get('CurrentStatus',[])
        codes=current if isinstance(current,list) else [current]
        printing=bool(online and 1 in codes)
        substatus=status.get('PrintInfo',{}).get('Status')
        control_pending=bool(p and ('print-control:'+p.board) in self.pending)
        self.pause_button.setEnabled(bool(printing and substatus is not None and substatus not in {5,6,7,8,9} and not control_pending))
        self.resume_button.setEnabled(bool(printing and substatus==6 and not control_pending))
        self.stop_button.setEnabled(bool(printing and substatus not in {7,8,9} and not control_pending))
        self.print_settings_button.setEnabled(bool(printing and substatus is not None and substatus not in (7,8,9) and status.get('PrintInfo',{}).get('TaskId')))
        self.camera_settings_button.setEnabled(bool(online and idle))
        self.delete_button.setEnabled(bool(idle and remote))
        self.download_button.setEnabled(bool(online and remote and all(f.get('downloadable') for f in remote)))
        other = any(board != self.selected and q.model.casefold() == p.model.casefold() for board, q in self.printers.items()) if p else False
        self.relay_button.setEnabled(bool(online and remote and other and all(f.get('downloadable') for f in remote)))
        self.camera_button.setEnabled(bool(online or self.camera_worker))
        if self.is_cloud_selected():
            self.camera_button.setEnabled(bool(self.camera_worker) or self.cloud.signed_in)
            self.camera_button.setToolTip('View the printer camera over the ELEGOO cloud.')
        self.refresh_button.setEnabled(bool(p and self.file_task_key() not in self.pending))
        if hasattr(self, 'selection_label'):
            self.selection_label.setText(f'{len(local)} PC file(s) selected  ·  {len(remote)} printer file(s) selected' + ('  ·  Upload and delete available when idle' if online and not idle else ''))
        self.upload_button.setToolTip('Upload selected PC slices. Existing printer filenames are never replaced.')
        self.delete_button.setToolTip('Delete selected printer slices after confirmation. Printer must be idle.')
        self.relay_button.setToolTip('Requires another discovered printer of the same model.')
        if self.is_cloud_selected():
            self.cloud_update_actions()
        if hasattr(self, 'cloud_section'):
            self.cloud_section.update_view()

    def download_selected(self):
        p = self.current_printer()
        files = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        if not p or not files:
            return
        folder = QFileDialog.getExistingDirectory(self, 'Download printer files to…', str(self.local_folder))
        if not folder:
            return
        for entry in files:
            self.transfers.add('Download', entry['name'], p.name, 'This PC', printer=p.serializable(), file=entry, folder=folder)
        self.notify_queued(len(files))

    def upload_selected(self):
        p = self.current_printer()
        paths = self.selected_data(self.local_table)
        if p:
            for path in paths:
                self.transfers.add('Upload', Path(path).name, 'This PC', p.name, printer=p.serializable(), path=path)
            self.notify_queued(len(paths))

    def relay_selected(self):
        source = self.current_printer()
        files = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        if not source or not files:
            return
        destinations = [p for p in self.printers.values() if p.board != source.board and p.model.casefold() == source.model.casefold()]
        if not destinations:
            return
        options = [f'{p.name} — {p.ip}' for p in destinations]
        text, ok = QInputDialog.getItem(self, 'Copy to another printer', 'Destination (same model):', options, editable=False)
        if ok:
            destination = destinations[options.index(text)]
            for entry in files:
                self.transfers.add('Relay', entry['name'], source.name, destination.name,
                    printer=source.serializable(), destination=destination.serializable(), file=entry)
            self.notify_queued(len(files))

    def delete_selected(self):
        if self.is_cloud_selected():
            return self.cloud_delete_selected()
        p = self.current_printer()
        files = [f for f in self.selected_data(self.remote_table) if not f.get('is_dir')]
        if not p or not files:
            return
        names = '\n'.join(f['name'] for f in files[:8])
        if len(files) > 8:
            names += f'\n…and {len(files)-8} more'
        reply = QMessageBox.question(self, 'Delete printer files?',
            f'Permanently delete {len(files)} slice(s) from {p.name}?\n\n{names}',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if reply == QMessageBox.StandardButton.Yes:
            self.transfers.add('Delete', f'{len(files)} selected slices', p.name, 'Delete', printer=p.serializable(), files=files)
            self.notify_queued(1)

    def notify_queued(self, count):
        self.statusBar().showMessage(f'{count} operation(s) queued')

    def on_monitor(self, board, values):
        token = values.get('_monitor_token')
        if token and getattr(self.monitors.get(board), 'token', None) != token:
            return
        self.update_pause_alert(board, values)
        self.states[board] = values
        if values.get('attributes') and board in self.printers:
            self.printers[board].attributes = values['attributes']
        self.refresh_printer_list()
        if board == self.selected:
            self.render_status()
            self.update_actions()
        elif self.is_cloud_selected() and board == self.cloud_serial():
            self.render_status()

    def show_alert_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def update_pause_alert(self, board, values):
        # A lost connection is not evidence that the touchscreen prompt cleared.
        if not values.get('online'):
            return
        info = values.get('status', {}).get('PrintInfo', {})
        if info.get('Status') == 6:
            key = (info.get('TaskId'), info.get('Filename'))
            previous = self.pause_alerts.get(board)
            printer = self.printers.get(board)
            name = printer.name if printer else board
            message = f'{name}: print paused — check the printer touchscreen for a resin, film, or other prompt.'
            if info.get('Filename'):
                message += '\nFile: ' + str(info['Filename'])
            self.pause_alerts[board] = (key, message)
            if previous is None or previous[0] != key:
                QApplication.alert(self, 0)
                self.statusBar().showMessage(message)
                if self.tray.isVisible():
                    self.tray.showMessage('Printer needs attention', message,
                                          QSystemTrayIcon.MessageIcon.Warning, 15000)
        elif info.get('Status') is not None or core.machine_status(values.get('status', {})) == 'Idle':
            self.pause_alerts.pop(board, None)
        self.attention_banner.setText('\n\n'.join(item[1] for item in self.pause_alerts.values()))
        self.attention_banner.setVisible(bool(self.pause_alerts))

    def render_status(self):
        self.render_dashboard_status()
        if self.camera_popup is not None and self.camera_popup.isVisible():
            self.camera_popup.sync_status()

    def render_dashboard_status(self):
        if self.is_cloud_selected():
            self.render_cloud_status()
            return
        state = self.states.get(self.selected, {})
        if not state.get('online'):
            self.state_label.setText('Not connected')
            self.connection_label.setText(state.get('error', 'Waiting for status…'))
            self.print_progress.setValue(0)
            self.job_label.setText('Waiting for printer')
            self.layer_label.setText('Layers —')
            self.time_label.setText('Elapsed —   ·   Remaining —')
            self.temp_label.setText('Tank —   ·   UV LED —')
            self.memory_label.setText('Storage —   ·   Release film —')
            return
        status, attrs = state.get('status', {}), state.get('attributes', {})
        self.state_label.setText(core.machine_status(status))
        info = status.get('PrintInfo', {})
        active = core.machine_status(status) == 'Printing'
        if active and info.get('Status')==6:
            self.state_label.setText('Paused')
        elif active and info.get('Status')==5:
            self.state_label.setText('Pausing')
        elif active and info.get('Status')==7:
            self.state_label.setText('Stopping')
        self.job_label.setText((info.get('Filename') or 'Print in progress') if active else 'No active print')
        current, total = info.get('CurrentLayer', 0), info.get('TotalLayer', 0)
        self.print_progress.setValue(round(current / max(total, 1) * 100) if active else 0)
        self.layer_label.setText(f'Layer {current:,} / {total:,}' if active else 'Printer is idle' if self.state_label.text() == 'Idle' else self.state_label.text())
        self.time_label.setText(print_times(info, active))
        tank, uv = temperatures(status)
        self.temp_label.setText(f'Tank {tank}   ·   UV LED {uv}')
        memory = attrs.get('RemainingMemory')
        film = status.get('ReleaseFilm')
        self.memory_label.setText(f'Free storage {human_size(memory)}   ·   Release film {film:,} cycles' if isinstance(film, int) else f'Free storage {human_size(memory)}')
        self.connection_label.setText(f'Connected over {attrs.get("NetworkStatus") or "LAN"}  ·  Status updates every 5 seconds')

    def on_queue(self, jobs):
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in self.queue_table.selectedItems() if item.column() == 0}
        self.queue_table.blockSignals(True)
        self.queue_table.setRowCount(len(jobs))
        changed = False
        for row, job in enumerate(jobs):
            first = QTableWidgetItem(f'{job["kind"]}  ·  {job["name"]}')
            first.setData(Qt.ItemDataRole.UserRole, job['id'])
            first.setToolTip(job.get('detail', ''))
            self.queue_table.setItem(row, 0, first)
            self.queue_table.setItem(row, 1, QTableWidgetItem(f'{job["source"]} → {job["target"]}'))
            state_item = QTableWidgetItem(job['status'])
            if job['status'] == 'Failed':
                state_item.setForeground(QColor('#f0b4ac'))
            elif job['status'] == 'Completed':
                state_item.setForeground(QColor('#b9e4c7'))
            if job['status'] == 'Failed' and 'Console login failed' in job.get('detail', ''):
                self.console_credentials.pop(job.get('payload', {}).get('printer', {}).get('board'), None)
            self.queue_table.setItem(row, 2, state_item)
            self.queue_table.setItem(row, 3, QTableWidgetItem(f'{job.get("percent", 0)}%'))
            if job['id'] in selected:
                first.setSelected(True)
            if job['status'] == 'Completed' and self.last_queue_states.get(job['id']) != 'Completed':
                changed = True
            self.last_queue_states[job['id']] = job['status']
        self.queue_table.blockSignals(False)
        running = sum(j['status'] in {'Queued', 'Running'} for j in jobs)
        failed = [j for j in jobs if j['status'] in {'Failed', 'Interrupted'}]
        active = next((j for j in jobs if j['status'] == 'Running'), None)
        if active:
            self.transfer_summary.setText(f'{active["kind"]}: {active["name"]}  ·  {max(0,running-1)} queued')
            self.transfer_progress.setRange(0, 100)
            self.transfer_progress.setValue(active.get('percent', 0))
            self.transfer_summary.setToolTip(active.get('detail', ''))
        elif failed:
            self.transfer_summary.setText(f'{len(failed)} operation(s) need attention · Open Details')
            self.transfer_progress.setValue(0)
        elif jobs:
            self.transfer_summary.setText('Finished · ' + jobs[-1]['status'])
            self.transfer_progress.setValue(100 if jobs[-1]['status'] == 'Completed' else 0)
        else:
            self.transfer_summary.setText('No transfers running')
            self.transfer_progress.setValue(0)
        self.cancel_transfer_button.setEnabled(bool(running))
        self.retry_transfer_button.setEnabled(bool(failed or any(j['status'] == 'Cancelled' for j in jobs)))
        if changed:
            self.load_local()
            if not self.offline:
                self.refresh_files()
        self.show_job_detail()
        self.update_actions()

    def selected_job_ids(self):
        return [self.queue_table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole) for index in self.queue_table.selectionModel().selectedRows()]

    def show_job_detail(self):
        if not hasattr(self, 'transfers'):
            return
        ids = set(self.selected_job_ids())
        jobs = [j for j in self.transfers.snapshot() if j['id'] in ids]
        self.queue_detail.setText('\n'.join(f'{j["name"]}: {j.get("detail", "")}' for j in jobs) or 'Select a transfer for details.')

    def retry_jobs(self):
        ids = self.selected_job_ids() or [j['id'] for j in self.transfers.snapshot() if j['status'] in {'Failed', 'Interrupted', 'Cancelled'}]
        for job in self.transfers.snapshot():
            if job['id'] in ids and job['kind'] in {'Print','Upload & print'}:
                p=core.Printer(**job['payload']['printer'])
                if not self.confirm_print(p,job['name'],job['source']):return
            if job['id'] in ids and job['kind'] in {'Copy storage', 'Move storage'} and job['payload']['destination_volume'] == 'usb':
                p = core.Printer(**job['payload']['printer'])
                if not self.ensure_console_credentials(p):
                    return
            if job['id'] in ids and job['kind']=='Rename':
                entry=job['payload']['file']
                if entry.get('volume','internal')!='internal' or entry.get('directory'):
                    if not self.ensure_console_credentials(core.Printer(**job['payload']['printer'])):return
        self.transfers.retry(ids)

    def cancel_jobs(self):
        ids = self.selected_job_ids() or [j['id'] for j in self.transfers.snapshot() if j['status'] in {'Queued', 'Running'}]
        self.transfers.cancel_jobs(ids)

    def open_camera_popup(self):
        if self.camera_popup is None:
            self.camera_popup = CameraPopup(self)
        self.camera_popup.sync_status()
        self.camera_popup.show_frame(self.camera_image, self.camera_status.text())
        self.camera_popup.showNormal()
        self.camera_popup.raise_()
        self.camera_popup.activateWindow()
        return self.camera_popup

    def toggle_camera(self):
        if self.camera_worker:
            self.stop_camera()
            return
        p = self.current_printer()
        if self.is_cloud_selected():
            import resinlink_rtc
            problem = resinlink_rtc.runtime_problem()
            if problem or not self.cloud.signed_in:
                self.camera_status.setText(problem or 'Sign in to ELEGOO cloud to view the camera.')
                return
            serial = self.cloud_serial()
            matrix = self.cloud.matrix
            self.set_camera_ratio(DEFAULT_CAMERA_RATIO)
            self.camera_source = 'cloud'
            self.camera_worker = resinlink_rtc.CloudCamera(lambda: matrix.rtc_credentials(serial), self.events)
            self.camera_button.setText('Stop camera')
            self.camera_status.setText('Connecting to cloud camera…')
            return
        if p:
            self.camera_source = 'lan'
            self.camera_worker = Camera(p, self.events)
            self.camera_button.setText('Stop camera')

    def stop_camera(self):
        if self.camera_worker:
            self.camera_worker.stop.set()
            self.camera_worker = None
        self.camera_image = None
        self.camera_view.clear()
        if getattr(self, 'camera_popup', None) is not None:
            self.camera_popup.show_frame(None, 'Camera off')
        self.camera_view.setText('LIVE CAMERA\n\nStart the camera to view this printer.')
        self.camera_button.setText('Start camera')
        self.camera_status.setText('Camera off')

    def on_camera(self, token, image):
        if self.camera_worker and self.camera_worker.token == token and not self.camera_worker.stop.is_set():
            self.camera_image = image
            self.paint_camera()

    def paint_camera(self):
        if self.camera_image:
            if self.camera_image.height():
                self.set_camera_ratio(self.camera_image.width() / self.camera_image.height())
            self.camera_view.setPixmap(scaled_camera_frame(self.camera_image, self.camera_view))
        if self.camera_popup is not None and self.camera_popup.isVisible():
            self.camera_popup.show_frame(self.camera_image, self.camera_status.text())

    def set_camera_ratio(self, ratio):
        if ratio and abs(ratio - self.camera_ratio) > 0.001:
            self.camera_ratio = ratio
            self.fit_camera()

    def fit_camera(self):
        """Give the camera frame the video's aspect ratio at the row height, so no black bars show."""
        if not hasattr(self, 'camera_enlarge_button'):
            return
        view = self.camera_view
        frame = view.frameWidth() * 2
        height = max(1, view.height() - frame)
        width = int(round(height * self.camera_ratio)) + frame
        view.setFixedWidth(width)

    def on_camera_state(self, token, message):
        if self.camera_worker and self.camera_worker.token == token:
            self.camera_status.setText(message)
            if self.camera_popup is not None:
                self.camera_popup.status.setText(message)
            if message.startswith('Camera unavailable'):
                self.camera_worker.stop.set()
                self.camera_worker = None
                self.camera_button.setText('Start camera')

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'camera_image'):
            self.fit_camera()
            self.paint_camera()

    def closeEvent(self, event):
        active = any(j['status'] in {'Queued', 'Running'} for j in self.transfers.snapshot())
        if active:
            answer = QMessageBox.question(self, 'Transfers are active',
                'Cancel remaining transfers and close? Partial downloads will be retained for retry.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if not self.updater.request_close():
            event.ignore()
            return
        self.updater.shutdown()
        self.transfers.shutdown()
        self.stop_camera()
        self.cloud.shutdown()
        if self.camera_popup is not None:
            self.camera_popup.close()
        for monitor in self.monitors.values():
            monitor.stop.set()
        self.save_settings()
        event.accept()


def cloud_selftest(out):
    """Hidden packaging check: locate the Agora SDK, start Playwright, launch the headless browser
    and load the SDK page. Uses no credentials and sends nothing to any printer."""
    import traceback
    result = {'frozen': bool(getattr(sys, 'frozen', False)), 'meipass': getattr(sys, '_MEIPASS', None), 'ok': False}
    try:
        import resinlink_rtm as rtm
        from playwright.sync_api import sync_playwright
        sdk_path = rtm.find_sdk()
        result['sdk'] = str(sdk_path) if sdk_path else None
        result['runtime_problem'] = rtm.runtime_problem()
        if sdk_path is None:
            raise RuntimeError('Agora RTM SDK not found')
        sdk = sdk_path.read_text(encoding='utf-8')
        from resinlink_browser import configure_bundled_browser
        configure_bundled_browser()
        manager = sync_playwright().start()
        try:
            browser, errors = None, []
            for channel in rtm.browser_channels():
                try:
                    browser = manager.chromium.launch(channel=channel, headless=True) if channel else \
                        manager.chromium.launch(headless=True)
                    result['browser'] = channel or 'chromium'
                    break
                except Exception as error:
                    errors.append(f'{channel or "chromium"}: {str(error).splitlines()[0]}')
            result['launch_errors'] = errors
            if browser is None:
                raise RuntimeError('no browser launched')
            result['browser_version'] = browser.version
            page = browser.new_page()
            page.route(rtm.FAKE_ORIGIN + '**', lambda route: route.fulfill(
                content_type='text/html', body='<!doctype html><html><body></body></html>'))
            page.goto(rtm.FAKE_ORIGIN, timeout=15000)
            page.add_script_tag(content=sdk)
            result['agora_rtm_global'] = page.evaluate('() => typeof window.AgoraRTM')
            result['ok'] = result['agora_rtm_global'] == 'object'
            import resinlink_rtc
            rtc_sdk = resinlink_rtc.find_sdk()
            result['rtc_sdk'] = str(rtc_sdk) if rtc_sdk else None
            if rtc_sdk is None:
                raise RuntimeError('Agora RTC SDK not found')
            rtc_page = browser.new_page()
            rtc_page.route(resinlink_rtc.FAKE_ORIGIN + '**', lambda route: route.fulfill(
                content_type='text/html', body='<!doctype html><html><body></body></html>'))
            rtc_page.goto(resinlink_rtc.FAKE_ORIGIN, timeout=15000)
            rtc_page.add_script_tag(content=rtc_sdk.read_text(encoding='utf-8'))
            result['agora_rtc_global'] = rtc_page.evaluate('() => typeof window.AgoraRTC')
            result['h264_decode'] = rtc_page.evaluate('() => typeof MediaSource !== "undefined" && MediaSource.isTypeSupported("video/mp4; codecs=avc1.42E01E")')
            result['ok'] = result['ok'] and result['agora_rtc_global'] == 'object'
            browser.close()
        finally:
            manager.stop()
    except Exception:
        result['error'] = traceback.format_exc()
    Path(out).write_text(json.dumps(result, indent=2, default=str), encoding='utf-8')
    return 0 if result['ok'] else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--experimental-parameters', action='store_true', help='Enable unsupported legacy parameter research controls (not working on tested firmware)')
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--smoke', action='store_true', help='Open briefly and exit for packaging checks')
    parser.add_argument('--cloud', action='store_true', help='Show ELEGOO cloud printers in the printer list at startup')
    parser.add_argument('--verify-build', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--cloud-selftest', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--cloud-screenshot', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if '--cloud-selftest' in sys.argv[1:]:
        pre = argparse.ArgumentParser(add_help=False)
        pre.add_argument('--cloud-selftest', type=Path)
        known, _ = pre.parse_known_args()
        return cloud_selftest(known.cloud_selftest)
    application = QApplication(sys.argv[:1])
    application.setApplicationName('ResinLink')
    application.setOrganizationName('ResinLink')
    application.setStyle('Fusion')
    application.setStyleSheet(STYLE)
    try:
        data_dir = Path(args.data_dir) if args.data_dir is not None else default_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=data_dir):
            pass
    except OSError as error:
        QMessageBox.critical(None, 'Cannot open application data',
            'ResinLink could not create or write its application-data folder.\n\n'
            + str(error) + '\n\nChoose a writable folder with --data-dir.')
        return 1
    lock = QLockFile(str(data_dir / 'resinlink.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, 'ResinLink is already running', 'ResinLink is already using this data folder. Open the existing window.')
        return 0
    try:
        window = MainWindow(data_dir, args.offline or args.smoke, args.experimental_parameters)
    except OSError as error:
        QMessageBox.critical(None, 'Cannot open application data', str(error))
        return 1
    window.show()
    if not args.smoke:
        from resinlink_update import cleanup_after_startup
        QTimer.singleShot(5000, lambda: threading.Thread(
            target=cleanup_after_startup, daemon=True, name='resinlink-backup-cleanup').start())
    if args.cloud:
        QTimer.singleShot(300, lambda: window.set_list_mode('cloud'))
    if args.smoke:
        QTimer.singleShot(1000, window.close)
    if args.cloud_screenshot:
        # Hidden packaging check: Cloud list, first account printer selected, read-only status/file polling, then a PNG.
        previous_mode = window.settings.get('printer_list_mode', 'local')
        window.resize(1500, 950)
        window.set_list_mode('cloud', ask=False)
        shot = {'done': False}
        def take_shot(success):
            if shot['done']:
                return
            shot['done'] = True
            target = Path(args.cloud_screenshot)
            target.parent.mkdir(parents=True, exist_ok=True)
            window.grab().save(str(target))
            info = {'success': success, 'signed_in': window.cloud.signed_in, 'state': window.cloud.state,
                    'selected': window.selected, 'files': len(window.files), 'z': window.cloud.status.get('z')}
            target.with_suffix('.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
            window.settings['printer_list_mode'] = previous_mode
            window.save_settings()
            shot_timer.stop()
            window.close()
        def inspect_shot():
            if window.selected is None and window.device_list.count():
                window.device_list.setCurrentRow(0)
            if window.is_cloud_selected() and window.cloud.connected and window.cloud.status and window.files:
                QTimer.singleShot(1500, lambda: take_shot(True))
        shot_timer = QTimer()
        shot_timer.timeout.connect(inspect_shot)
        shot_timer.start(500)
        QTimer.singleShot(90000, lambda: take_shot(False))
    if args.verify_build:
        verification = {'camera_started': False}
        def finish_check(success):
            state = {'success': success, 'printers': len(window.printers), 'files': len(window.files),
                     'camera': window.camera_image is not None, 'camera_status': window.camera_status.text()}
            (data_dir / 'build-check.json').write_text(json.dumps(state, indent=2), encoding='utf-8')
            window.grab().save(str(data_dir / 'build-check.png'))
            verify_timer.stop()
            window.close()
            application.exit(0 if success else 1)
        def inspect_build():
            if window.selected and window.states.get(window.selected, {}).get('online') and not verification['camera_started']:
                window.toggle_camera()
                verification['camera_started'] = True
            if window.files and window.camera_image is not None:
                finish_check(True)
        verify_timer = QTimer()
        verify_timer.timeout.connect(inspect_build)
        verify_timer.start(250)
        QTimer.singleShot(30000, lambda: finish_check(False))
    return application.exec()


if __name__ == '__main__':
    sys.exit(main())
