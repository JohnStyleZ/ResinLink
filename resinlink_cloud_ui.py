"""ResinLink window for ELEGOO cloud control (stock firmware, internet required)."""
from __future__ import annotations

import os
import threading
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QMessageBox, QProgressBar, QPushButton, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget, QHeaderView)

import resinlink_cloud as cloud
import resinlink_rtm as rtm

REFRESH_MS = 5000


def _button(text, action, kind=None):
    result = QPushButton(text)
    result.clicked.connect(lambda checked=False: action())
    if kind:
        result.setObjectName(kind)
    return result


def _label(text='', kind=None):
    result = QLabel(text)
    if kind:
        result.setObjectName(kind)
    return result


def _table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for column in range(1, len(headers)):
        table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
    return table


def _when(epoch):
    try:
        return datetime.fromtimestamp(float(epoch)).strftime('%Y-%m-%d %H:%M') if epoch else '—'
    except (OverflowError, OSError, ValueError):
        return '—'


def _minutes(seconds):
    seconds = int(seconds or 0)
    return f'{seconds // 3600}h {seconds % 3600 // 60:02d}m' if seconds >= 3600 else f'{seconds // 60}m {seconds % 60:02d}s'


class _Events(QObject):
    done = Signal(str, object, object)
    link_state = Signal(str)


class LoginDialog(QDialog):
    def __init__(self, parent, email=''):
        super().__init__(parent)
        self.setWindowTitle('Sign in to ELEGOO cloud')
        layout = QVBoxLayout(self)
        note = _label('Use the ELEGOO account your printer is bound to (the one in the ELEGOO app). '
                      'ResinLink sends the password only to ELEGOO, encrypted, and does not save it. '
                      'Session tokens are kept in your ResinLink app-data folder until you sign out.', 'muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.email = QLineEdit(email or os.environ.get('ELEGOO_EMAIL', ''))
        self.password = QLineEdit(os.environ.get('ELEGOO_PASSWORD', ''))
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('E-mail', self.email)
        form.addRow('Password', self.password)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        (self.password if self.email.text() else self.email).setFocus()


class CloudWindow(QDialog):
    def __init__(self, data_dir, parent=None, matrix=None, link_factory=None):
        super().__init__(parent)
        self.setWindowTitle('ResinLink — ELEGOO cloud control')
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.resize(1080, 760)
        self.events = _Events()
        self.events.done.connect(self._finished)
        self.events.link_state.connect(self._link_state)
        self.pending = {}
        self.matrix = matrix or cloud.MatrixClient(cloud.SessionStore(data_dir / cloud.SESSION_FILE))
        self.link_factory = link_factory or rtm.open_link
        self.link = None
        self.printers = []
        self.printer = None
        self.device, self.job, self.attrs = {}, {}, {}
        self.files = []
        self.history = []
        self.status = {}
        self._build()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self._update_account()
        problem = rtm.runtime_problem()
        if problem:
            self.log('Setup needed: ' + problem)
            self.link_label.setText(problem)
        elif self.matrix.signed_in:
            QTimer.singleShot(100, self.load_printers)

    # ------------------------------------------------------------------ layout
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 14)
        banner = _label('Cloud control works through ELEGOO\'s servers: the printer and this PC need internet access, and the '
                        'printer must be bound to your ELEGOO account. Stock firmware offers no LAN path for these commands.', 'muted')
        banner.setWordWrap(True)
        layout.addWidget(banner)
        top = QHBoxLayout()
        self.account_label = _label('Not signed in')
        top.addWidget(self.account_label)
        self.sign_in_button = _button('Sign in…', self.sign_in, 'primary')
        self.sign_out_button = _button('Sign out', self.sign_out)
        top.addWidget(self.sign_in_button)
        top.addWidget(self.sign_out_button)
        top.addSpacing(20)
        top.addWidget(_label('Printer'))
        self.printer_combo = QComboBox()
        self.printer_combo.setMinimumWidth(240)
        top.addWidget(self.printer_combo)
        self.connect_button = _button('Connect', self.connect_printer, 'primary')
        top.addWidget(self.connect_button)
        top.addStretch()
        layout.addLayout(top)
        self.link_label = _label('Not connected', 'muted')
        self.link_label.setWordWrap(True)
        layout.addWidget(self.link_label)

        body = QHBoxLayout()
        status = QWidget()
        grid = QGridLayout(status)
        grid.setContentsMargins(0, 8, 12, 0)
        self.values = {}
        rows = [('name', 'Printer'), ('firmware', 'Firmware'), ('z', 'Z position'), ('light', 'Light'),
                ('film', 'Release film'), ('state', 'Print'), ('file', 'File'), ('layer', 'Layer'),
                ('exposure', 'Exposure'), ('bottom', 'Bottom')]
        grid.addWidget(_label('LIVE STATUS', 'eyebrow'), 0, 0, 1, 2)
        for index, (key, title) in enumerate(rows, 1):
            grid.addWidget(_label(title, 'muted'), index, 0)
            value = _label('—')
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(value, index, 1)
            self.values[key] = value
        self.values['z'].setObjectName('metric')
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(7)
        grid.addWidget(self.progress, len(rows) + 1, 0, 1, 2)
        refresh_row = QHBoxLayout()
        self.auto_refresh = QCheckBox('Auto-refresh')
        self.auto_refresh.setChecked(True)
        self.auto_refresh.toggled.connect(self._auto_refresh_changed)
        refresh_row.addWidget(self.auto_refresh)
        self.refresh_button = _button('Refresh', self.refresh_status)
        refresh_row.addWidget(self.refresh_button)
        grid.addLayout(refresh_row, len(rows) + 2, 0, 1, 2)
        grid.setRowStretch(len(rows) + 3, 1)
        status.setFixedWidth(330)
        body.addWidget(status)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._control_tab(), 'Control')
        self.tabs.addTab(self._exposure_tab(), 'Live exposure')
        self.tabs.addTab(self._files_tab(), 'Files')
        self.tabs.addTab(self._history_tab(), 'History')
        body.addWidget(self.tabs, 1)
        layout.addLayout(body, 1)
        layout.addWidget(_label('ACTIVITY', 'eyebrow'))
        self.log_list = QListWidget()
        self.log_list.setMaximumHeight(110)
        layout.addWidget(self.log_list)
        self.connected_widgets = [self.refresh_button, *self.control_buttons, self.apply_exposure_button,
                                  self.load_files_button, self.load_history_button]
        self._set_connected(False)

    def _control_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.addWidget(_label('Z AXIS', 'eyebrow'))
        row = QHBoxLayout()
        row.addWidget(_label('Distance'))
        self.distance = QDoubleSpinBox()
        self.distance.setRange(0.01, cloud.MAX_MOVE_MM)
        self.distance.setDecimals(2)
        self.distance.setSingleStep(0.1)
        self.distance.setValue(1.0)
        self.distance.setSuffix(' mm')
        row.addWidget(self.distance)
        for preset in (0.1, 1, 10, 50):
            row.addWidget(_button(f'{preset:g}', lambda value=preset: self.distance.setValue(value)))
        row.addStretch()
        layout.addLayout(row)
        moves = QHBoxLayout()
        self.up_button = _button('▲ Move up', lambda: self.move(True))
        self.down_button = _button('▼ Move down', lambda: self.move(False))
        self.home_button = _button('Home Z…', self.home)
        self.stop_motion_button = _button('■ STOP MOTION', self.stop_motion, 'danger')
        self.stop_motion_button.setToolTip('Emergency stop for the Z motor (Cmd 146).')
        for b in (self.up_button, self.down_button, self.home_button, self.stop_motion_button):
            moves.addWidget(b)
        moves.addStretch()
        layout.addLayout(moves)
        hint = _label(f'Moves up to {cloud.MAX_MOVE_MM:g} mm. Moves over {cloud.CONFIRM_MOVE_MM:g} mm ask for confirmation. '
                      'Make sure the plate and vat are clear before moving. Motion is blocked while a print is active.', 'muted')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addSpacing(12)
        layout.addWidget(_label('LIGHT', 'eyebrow'))
        lights = QHBoxLayout()
        self.light_on_button = _button('Light on', lambda: self.set_light(True))
        self.light_off_button = _button('Light off', lambda: self.set_light(False))
        lights.addWidget(self.light_on_button)
        lights.addWidget(self.light_off_button)
        lights.addStretch()
        layout.addLayout(lights)
        layout.addSpacing(12)
        layout.addWidget(_label('CURRENT PRINT', 'eyebrow'))
        prints = QHBoxLayout()
        self.pause_button = _button('Pause', lambda: self.print_action('pause'))
        self.resume_button = _button('Resume', lambda: self.print_action('resume'))
        self.stop_print_button = _button('Stop print…', lambda: self.print_action('stop'), 'danger')
        for b in (self.pause_button, self.resume_button, self.stop_print_button):
            prints.addWidget(b)
        prints.addStretch()
        layout.addLayout(prints)
        layout.addSpacing(12)
        layout.addWidget(_label('PRINTER', 'eyebrow'))
        other = QHBoxLayout()
        self.rename_button = _button('Rename printer…', self.rename)
        other.addWidget(self.rename_button)
        other.addStretch()
        layout.addLayout(other)
        layout.addStretch()
        self.control_buttons = [self.up_button, self.down_button, self.home_button, self.stop_motion_button,
                                self.light_on_button, self.light_off_button, self.pause_button, self.resume_button,
                                self.stop_print_button, self.rename_button]
        return page

    def _seconds_box(self):
        box = QDoubleSpinBox()
        box.setRange(cloud.MIN_EXPOSURE_S, cloud.MAX_EXPOSURE_S)
        box.setDecimals(3)
        box.setSingleStep(0.1)
        box.setSuffix(' s')
        return box

    def _exposure_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        info = _label('Changes the running print through Cmd 135 (values are sent to the printer in milliseconds). '
                      'Use it during a print; the effect has not been hardware-verified yet. The slice file is not changed, '
                      'so a reprint uses the file\'s original values. Tick only the values you want to change.', 'muted')
        info.setWordWrap(True)
        layout.addWidget(info)
        self.current_exposure = _label('Current job: —')
        layout.addWidget(self.current_exposure)
        form = QFormLayout()
        self.normal_check, self.normal_box = QCheckBox('Normal exposure'), self._seconds_box()
        self.normal_box.setValue(2.5)
        self.bottom_check, self.bottom_box = QCheckBox('Bottom exposure'), self._seconds_box()
        self.bottom_box.setValue(30)
        self.layers_check, self.layers_box = QCheckBox('Bottom layers'), QSpinBox()
        self.layers_box.setRange(1, cloud.MAX_BOTTOM_LAYERS)
        self.layers_box.setValue(4)
        form.addRow(self.normal_check, self.normal_box)
        form.addRow(self.bottom_check, self.bottom_box)
        form.addRow(self.layers_check, self.layers_box)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.apply_exposure_button = _button('Apply to running print…', self.apply_exposure, 'primary')
        row.addWidget(self.apply_exposure_button)
        row.addWidget(_button('Use current values', self.copy_current_exposure))
        row.addStretch()
        layout.addLayout(row)
        layout.addStretch()
        return page

    def _files_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        row = QHBoxLayout()
        self.storage_combo = QComboBox()
        self.storage_combo.addItem('Internal (/local)', '/local')
        self.storage_combo.addItem('USB (/usb)', '/usb')
        row.addWidget(self.storage_combo)
        self.load_files_button = _button('Load files', self.load_files)
        row.addWidget(self.load_files_button)
        self.storage_label = _label('', 'muted')
        row.addWidget(self.storage_label, 1)
        layout.addLayout(row)
        self.file_table = _table(['File', 'Layer height', 'Est. time'])
        self.file_table.itemSelectionChanged.connect(self._update_file_buttons)
        layout.addWidget(self.file_table, 1)
        actions = QHBoxLayout()
        self.info_button = _button('File info', self.file_info)
        self.print_button = _button('Print…', self.start_print, 'primary')
        self.delete_button = _button('Delete…', self.delete_files, 'danger')
        for b in (self.info_button, self.print_button, self.delete_button):
            actions.addWidget(b)
        actions.addStretch()
        layout.addLayout(actions)
        self.file_detail = _label('Select a file.', 'muted')
        self.file_detail.setWordWrap(True)
        layout.addWidget(self.file_detail)
        return page

    def _history_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        row = QHBoxLayout()
        self.load_history_button = _button('Load history', self.load_history)
        row.addWidget(self.load_history_button)
        row.addStretch()
        layout.addLayout(row)
        self.history_table = _table(['Job', 'Started', 'Duration', 'Status'])
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.itemSelectionChanged.connect(self.history_detail)
        layout.addWidget(self.history_table, 1)
        self.history_label = _label('Select a job for details.', 'muted')
        self.history_label.setWordWrap(True)
        self.history_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.history_label)
        return page

    # ------------------------------------------------------------------ plumbing
    def log(self, text):
        self.log_list.insertItem(0, datetime.now().strftime('%H:%M:%S  ') + text)
        while self.log_list.count() > 200:
            self.log_list.takeItem(self.log_list.count() - 1)

    def run(self, key, work, callback, quiet=False):
        if key in self.pending:
            return False
        self.pending[key] = (callback, quiet)
        def worker():
            try:
                self.events.done.emit(key, work(), None)
            except Exception as error:
                self.events.done.emit(key, None, error)
        threading.Thread(target=worker, daemon=True, name='cloud-' + key).start()
        return True

    def _finished(self, key, value, error):
        callback, quiet = self.pending.pop(key, (None, False))
        if error is not None:
            message = str(error) or type(error).__name__
            self.log(message)
            if isinstance(error, cloud.CloudAuthError):
                self._update_account()
                self._disconnect()
            if not quiet:
                QMessageBox.warning(self, 'Cloud control', message)
            return
        if callback:
            try:
                callback(value)
            except Exception as failure:
                self.log('Display error: ' + str(failure))

    def _link_state(self, text):
        self.link_label.setText(text)
        self.log(text)

    def _set_connected(self, connected):
        for widget in self.connected_widgets:
            widget.setEnabled(connected)
        self._update_file_buttons()
        self.connect_button.setText('Disconnect' if connected else 'Connect')

    def _model(self):
        return self.printer.model if self.printer else cloud.DEFAULT_MACHINE_TYPE

    def send(self, key, message, after=None, quiet=False):
        if not self.link:
            QMessageBox.information(self, 'Cloud control', 'Connect to a printer first.')
            return
        cmd = message['Cmd']
        if cmd not in cloud.READ_ONLY:
            self.log(f'Sending {cloud.COMMAND_NAMES[cmd]} (Cmd {cmd})')
        link = self.link
        def done(reply):
            if cmd not in cloud.READ_ONLY:
                self.log(cloud.format_ack(cmd, reply))
                QTimer.singleShot(600, self.refresh_status)
            if after:
                after(reply)
        self.run(key, lambda: link.request(message), done, quiet)

    # ------------------------------------------------------------------ account
    def _update_account(self):
        signed = self.matrix.signed_in
        self.account_label.setText('Signed in as ' + (self.matrix.email or 'ELEGOO account') if signed else 'Not signed in')
        self.sign_in_button.setVisible(not signed)
        self.sign_out_button.setVisible(signed)
        self.connect_button.setEnabled(signed and self.printer_combo.count() > 0)

    def sign_in(self):
        problem = rtm.runtime_problem()
        if problem:
            QMessageBox.information(self, 'Setup needed', problem)
            return
        dialog = LoginDialog(self, self.matrix.email)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        email, password = dialog.email.text().strip(), dialog.password.text()
        dialog.password.clear()
        self.log('Signing in…')
        def done(_):
            self.log('Signed in')
            self._update_account()
            self.load_printers()
        self.run('login', lambda: self.matrix.login(email, password), done)

    def sign_out(self):
        self._disconnect()
        self.matrix.logout()
        self.printers = []
        self.printer_combo.clear()
        self._update_account()
        self.log('Signed out; cached session removed')

    def load_printers(self):
        def done(printers):
            self.printers = printers
            self.printer_combo.clear()
            for p in printers:
                self.printer_combo.addItem(f'{p.name} · {p.model}', p.serial)
            self._update_account()
            self.log(f'{len(printers)} printer(s) bound to this account')
            if len(printers) == 1 and not self.link:
                self.connect_printer()
        self.run('printers', self.matrix.printers, done)

    # ------------------------------------------------------------------ connection
    def connect_printer(self):
        if self.link:
            self._disconnect()
            return
        index = self.printer_combo.currentIndex()
        if index < 0 or index >= len(self.printers):
            return
        self.printer = self.printers[index]
        self.connect_button.setEnabled(False)
        printer = self.printer
        def opened(link):
            self.link = link
            self.connect_button.setEnabled(True)
            self._set_connected(True)
            self.refresh_status(include_attributes=True)
            self._auto_refresh_changed(self.auto_refresh.isChecked())
        def work():
            link = self.link_factory(self.matrix, printer, on_state=self.events.link_state.emit)
            try:
                link.request(cloud.query(cloud.STATUS, printer.model))
            except Exception:
                link.close()
                raise
            return link
        if not self.run('connect', work, opened):
            self.connect_button.setEnabled(True)

    def _disconnect(self):
        self.timer.stop()
        link, self.link = self.link, None
        if link:
            threading.Thread(target=link.close, daemon=True).start()
            self.log('Disconnected')
        self.link_label.setText('Not connected')
        self._set_connected(False)
        self.connect_button.setEnabled(self.matrix.signed_in and self.printer_combo.count() > 0)

    def _auto_refresh_changed(self, enabled):
        if enabled and self.link:
            self.timer.start(REFRESH_MS)
        else:
            self.timer.stop()

    def refresh_status(self, include_attributes=False):
        if not self.link:
            return
        link, model = self.link, self._model()
        want_attrs = include_attributes or not self.attrs
        def work():
            result = {'device': link.request(cloud.query(cloud.STATUS, model))['Data'],
                      'job': link.request(cloud.query(cloud.PRINT_STATUS, model))['Data']}
            if want_attrs:
                result['attrs'] = link.request(cloud.query(cloud.ATTRIBUTES, model))['Data']
            return result
        self.run('status', work, self._show_status, quiet=True)

    def _show_status(self, values):
        self.device, self.job = values['device'], values['job']
        if 'attrs' in values:
            self.attrs = values['attrs']
        s = cloud.summarize_status(self.device, self.job, self.attrs)
        self.status = s
        self.values['name'].setText(s['name'] or (self.printer.name if self.printer else '—'))
        self.values['firmware'].setText(s['firmware'] or '—')
        self.values['z'].setText(f"{s['z']:.2f} mm" if isinstance(s['z'], (int, float)) else '—')
        self.values['light'].setText('—' if s['light_on'] is None else ('On' if s['light_on'] else 'Off'))
        film = s['release_film']
        self.values['film'].setText(f"{film:,} / {s['release_film_max']:,} cycles" if film is not None and s['release_film_max']
                                    else (f'{film:,} cycles' if film is not None else '—'))
        self.values['state'].setText('Printing / active job' if s['printing'] else s['state'])
        self.values['file'].setText(s['file'].rsplit('/', 1)[-1] if s['file'] else '—')
        self.values['layer'].setText(f"{s['layer']} / {s['layers']} ({s['progress']:.1f} %)" if s['layers'] else '—')
        self.values['exposure'].setText(f"{s['normal_exposure_s']:.3f} s" if s['printing'] else '—')
        self.values['bottom'].setText(f"{s['bottom_exposure_s']:.3f} s × {s['bottom_layers']} layers" if s['printing'] else '—')
        self.progress.setValue(int(s['progress']))
        self.current_exposure.setText(
            f"Current job: normal {s['normal_exposure_s']:.3f} s · bottom {s['bottom_exposure_s']:.3f} s · {s['bottom_layers']} bottom layers"
            if s['printing'] else 'Current job: no print running')
        for b in (self.up_button, self.down_button, self.home_button):
            b.setEnabled(bool(self.link) and not s['printing'])
        self.pause_button.setEnabled(bool(self.link) and s['printing'])
        self.resume_button.setEnabled(bool(self.link) and s['printing'])
        self.stop_print_button.setEnabled(bool(self.link) and s['printing'])

    # ------------------------------------------------------------------ control
    def _printing(self):
        return cloud.print_active(self.job)

    def confirm(self, title, text):
        answer = QMessageBox.question(self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def move(self, up):
        distance = round(self.distance.value(), 2)
        if self._printing():
            QMessageBox.warning(self, 'Move Z', 'A print is active. Stop the print before moving the Z axis.')
            return
        try:
            message = cloud.move_z(distance, up, self._model())
        except ValueError as error:
            QMessageBox.warning(self, 'Move Z', str(error))
            return
        direction = 'up' if up else 'down'
        if cloud.move_needs_confirmation(distance) and not self.confirm(
                'Confirm large move', f'Move the build plate {direction} by {distance:g} mm?\n\n'
                'Check that nothing blocks the plate. Moving down onto the vat or a cured part can damage the film or screen.'):
            return
        self.send('motion', message)

    def home(self):
        if self._printing():
            QMessageBox.warning(self, 'Home Z', 'A print is active. Stop the print before homing.')
            return
        if self.confirm('Home Z', 'Home the Z axis now? The plate moves to its home position.'):
            self.send('motion', cloud.home_z(self._model()))

    def stop_motion(self):
        if self.link:
            self.send('stop-motion', cloud.stop_motion(self._model()))

    def set_light(self, on):
        self.send('light', cloud.light(on, self._model()))

    def print_action(self, action):
        if action == 'stop' and not self.confirm('Stop print', 'Stop the current print? It cannot be resumed.'):
            return
        self.send('print-action', cloud.print_action(action, self._model()))

    def rename(self):
        current = self.status.get('name') or ''
        name, ok = QInputDialog.getText(self, 'Rename printer', f'New printer name (max {cloud.MAX_NAME_LENGTH} characters):',
                                        text=current or '')
        if not ok:
            return
        try:
            message = cloud.rename_printer(name, self._model())
        except ValueError as error:
            QMessageBox.warning(self, 'Rename printer', str(error))
            return
        def done(_):
            self.attrs = {}
            QTimer.singleShot(800, lambda: self.refresh_status(include_attributes=True))
        self.send('rename', message, done)

    # ------------------------------------------------------------------ exposure
    def copy_current_exposure(self):
        s = cloud.summarize_status(self.device, self.job, self.attrs)
        if not s['printing']:
            QMessageBox.information(self, 'Live exposure', 'No print is running, so there are no current values to copy.')
            return
        if s['normal_exposure_s'] >= cloud.MIN_EXPOSURE_S:
            self.normal_box.setValue(s['normal_exposure_s'])
        if s['bottom_exposure_s'] >= cloud.MIN_EXPOSURE_S:
            self.bottom_box.setValue(s['bottom_exposure_s'])
        if s['bottom_layers'] >= 1:
            self.layers_box.setValue(s['bottom_layers'])

    def apply_exposure(self):
        normal = round(self.normal_box.value(), 3) if self.normal_check.isChecked() else None
        bottom = round(self.bottom_box.value(), 3) if self.bottom_check.isChecked() else None
        layers = self.layers_box.value() if self.layers_check.isChecked() else None
        try:
            message = cloud.change_exposure(normal, bottom, layers, self._model())
        except ValueError as error:
            QMessageBox.warning(self, 'Live exposure', str(error))
            return
        changes = []
        if normal is not None:
            changes.append(f'Normal exposure → {normal:.3f} s ({message["Data"]["NormalExposureTime"]:g} ms)')
        if bottom is not None:
            changes.append(f'Bottom exposure → {bottom:.3f} s ({message["Data"]["BottomExposureTime"]:g} ms)')
        if layers is not None:
            changes.append(f'Bottom layers → {layers}')
        warnings = cloud.exposure_warnings(self.job, normal, bottom)
        text = '\n'.join(changes) + '\n\nWarnings:\n• ' + '\n• '.join(warnings) + '\n\nSend this change to the printer?'
        if self.confirm('Change exposure on the running print', text):
            self.send('exposure', message, lambda reply: QTimer.singleShot(1500, self.refresh_status))

    # ------------------------------------------------------------------ files
    def _selected_files(self):
        rows = sorted({index.row() for index in self.file_table.selectedIndexes()})
        return [self.file_table.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]

    def _update_file_buttons(self):
        if not hasattr(self, 'info_button'):
            return
        count = len(self._selected_files()) if hasattr(self, 'file_table') else 0
        connected = bool(self.link)
        self.info_button.setEnabled(connected and count == 1)
        self.print_button.setEnabled(connected and count == 1)
        self.delete_button.setEnabled(connected and count >= 1)

    def load_files(self):
        if not self.link:
            return
        link, model, path = self.link, self._model(), self.storage_combo.currentData()
        def work():
            roots = link.request(cloud.file_list('/', machine_type=model))['Data'].get('FileList') or []
            files = []
            for page in range(1, 41):
                batch = link.request(cloud.file_list(path, page, 50, model))['Data'].get('FileList') or []
                files += batch
                if len(batch) < 50:
                    break
            return roots, files
        def done(result):
            roots, files = result
            for root in roots:
                if root.get('Name') == path and root.get('TotalSize'):
                    used, total = root.get('UsedSize', 0), root['TotalSize']
                    self.storage_label.setText(f'{used / 1e9:.2f} GB used of {total / 1e9:.2f} GB')
            self.files = files
            self.file_table.setSortingEnabled(False)
            self.file_table.setRowCount(len(files))
            for row, item in enumerate(files):
                name = QTableWidgetItem(str(item.get('Name', '')).rsplit('/', 1)[-1])
                name.setData(Qt.ItemDataRole.UserRole, item.get('Name'))
                name.setToolTip(item.get('Name', ''))
                self.file_table.setItem(row, 0, name)
                height = item.get('LayerHeight')
                self.file_table.setItem(row, 1, QTableWidgetItem(f'{height:.3f} mm' if height else '—'))
                self.file_table.setItem(row, 2, QTableWidgetItem(_minutes(item.get('TotalTicks')) if item.get('TotalTicks') else '—'))
            self.file_table.setSortingEnabled(True)
            self.log(f'{len(files)} file(s) on {path}')
            self._update_file_buttons()
        self.run('files', work, done)

    def file_info(self):
        files = self._selected_files()
        if len(files) != 1:
            return
        self.file_detail.setText('Reading file info (the printer can take 10+ seconds)…')
        def done(reply):
            d = reply['Data']
            self.file_detail.setText(
                f"{d.get('Name', files[0])} · {d.get('TotalLayer', '?')} layers · {float(d.get('LayerHeight') or 0):.3f} mm · "
                f"{(d.get('FileSize') or 0) / 1e6:.1f} MB · est. {_minutes(d.get('TotalTicks'))} · resin {d.get('ResinName') or '—'}")
        self.send('file-info', cloud.file_info(files[0], self._model()), done)

    def start_print(self):
        files = self._selected_files()
        if len(files) != 1:
            return
        if self._printing():
            QMessageBox.warning(self, 'Print', 'A print is already active.')
            return
        try:
            message = cloud.start_print(files[0], 0, self._model())
        except ValueError as error:
            QMessageBox.warning(self, 'Print', str(error))
            return
        if self.confirm('Start print', f'Start printing {files[0]} now?\n\nCheck resin level, vat and build plate first. '
                        'Cloud print start has not been hardware-verified in ResinLink yet.'):
            self.send('start-print', message)

    def delete_files(self):
        files = self._selected_files()
        try:
            message = cloud.delete_files(files, self._model())
        except ValueError as error:
            QMessageBox.warning(self, 'Delete', str(error))
            return
        listing = '\n'.join(files[:15]) + (f'\n… and {len(files) - 15} more' if len(files) > 15 else '')
        if self.confirm('Delete from printer', f'Permanently delete {len(files)} file(s) from the printer?\n\n{listing}\n\n'
                        'This cannot be undone.'):
            self.send('delete', message, lambda reply: QTimer.singleShot(1000, self.load_files))

    # ------------------------------------------------------------------ history
    def load_history(self):
        def done(reply):
            data = reply['Data']
            samples = {s.get('TaskUID'): s for s in data.get('HistorySampleInfo') or [] if isinstance(s, dict)}
            self.history = [samples.get(uid, {'TaskUID': uid}) for uid in data.get('HistoryList') or []]
            self.history_table.setSortingEnabled(False)
            self.history_table.setRowCount(len(self.history))
            for row, item in enumerate(self.history):
                name = QTableWidgetItem(item.get('TaskName') or item.get('TaskUID', ''))
                name.setData(Qt.ItemDataRole.UserRole, item.get('TaskUID'))
                self.history_table.setItem(row, 0, name)
                self.history_table.setItem(row, 1, QTableWidgetItem(_when(item.get('BeginTime'))))
                self.history_table.setItem(row, 2, QTableWidgetItem(_minutes((item.get('PrintTime') or 0) / 1000) if item.get('PrintTime') else '—'))
                self.history_table.setItem(row, 3, QTableWidgetItem(str(item.get('TaskStatus', '—'))))
            self.log(f'{len(self.history)} history record(s)')
        self.send('history', cloud.query(cloud.HISTORY_LIST, self._model()), done)

    def history_detail(self):
        rows = {index.row() for index in self.history_table.selectedIndexes()}
        if len(rows) != 1 or not self.link:
            return
        uid = self.history_table.item(rows.pop(), 0).data(Qt.ItemDataRole.UserRole)
        try:
            message = cloud.history_detail(uid, self._model())
        except ValueError:
            return
        def done(reply):
            d = reply['Data']
            self.history_label.setText(
                f"{d.get('TaskName', uid)}\nStarted {_when(d.get('BeginTime'))} · ended {_when(d.get('EndTime'))} · "
                f"{_minutes((d.get('PrintTime') or 0) / 1000)} · layers printed {d.get('AlreadyPrintLayer', '?')} · "
                f"layer height {float(d.get('LayerHeight') or 0):.3f} mm\nResin {d.get('ResinName') or '—'} · "
                f"volume {float(d.get('Volume') or 0):.1f} ml · status {d.get('TaskStatus', '—')} · error {d.get('ErrorStatusReason', 0)}")
        self.send('history-detail', message, done, quiet=True)

    # ------------------------------------------------------------------ lifecycle
    def closeEvent(self, event):
        self._disconnect()
        super().closeEvent(event)
