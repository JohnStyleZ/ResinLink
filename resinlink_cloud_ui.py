"""ELEGOO cloud control page, embedded in the ResinLink main window.

Stock-firmware printers accept motion, light and job commands only through ELEGOO's cloud.
The page signs in inline (password or e-mailed code), restores the cached session silently,
refreshes tokens before they expire and keeps the printer connection open in the background.
"""
from __future__ import annotations

import threading
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QProgressBar,
    QPushButton, QSpinBox, QStackedWidget, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import resinlink_cloud as cloud
import resinlink_rtm as rtm

REFRESH_MS = 5000
TOKEN_CHECK_MS = 30 * 60 * 1000
PROACTIVE_REFRESH_S = 24 * 3600
RESTORE_RETRY_MS = 30000
CODE_COOLDOWN_S = 60
SETTING_PRINTER = 'cloud_printer'
INDICATOR = {'connected': ('#8fd7a6', 'Connected'), 'connecting': ('#e8c66a', 'Connecting…'),
             'offline': ('#f0a49a', 'Offline — retrying'), 'auth': ('#f0a49a', 'Sign-in required'),
             'kicked': ('#e8c66a', 'Paused — in use elsewhere'), 'idle': ('#7d8a90', 'Not connected')}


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
    link_state = Signal(object, str, str)


class CloudPanel(QWidget):
    """Cloud page for the main window's view stack."""

    def __init__(self, data_dir, parent=None, settings=None, save_settings=None, matrix=None, link_factory=None,
                 auto_start=True):
        super().__init__(parent)
        self.events = _Events()
        self.events.done.connect(self._finished)
        self.events.link_state.connect(self._link_state)
        self.pending = {}
        self.settings = settings if settings is not None else {}
        self.save_settings = save_settings or (lambda: None)
        self.matrix = matrix or cloud.MatrixClient(cloud.SessionStore(data_dir / cloud.SESSION_FILE))
        self.link_factory = link_factory or rtm.open_link
        self.link = None
        self.link_state = 'idle'
        self.printers = []
        self.printer = None
        self.device, self.job, self.attrs = {}, {}, {}
        self.status = {}
        self.files = []
        self.history = []
        self.code_cooldown = 0
        self.restoring = False
        self.page_visible = False
        self._build()
        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.refresh_status)
        self.token_timer = QTimer(self)
        self.token_timer.timeout.connect(self.check_tokens)
        self.retry_timer = QTimer(self)
        self.retry_timer.setSingleShot(True)
        self.retry_timer.timeout.connect(self.start)
        self.cooldown_timer = QTimer(self)
        self.cooldown_timer.timeout.connect(self._tick_cooldown)
        self.problem = rtm.runtime_problem()
        if self.problem:
            self.log('Setup needed: ' + self.problem)
        if auto_start:
            QTimer.singleShot(0, self.start)

    # ------------------------------------------------------------------ layout
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 24, 26, 16)
        outer.setSpacing(10)
        heading = QHBoxLayout()
        titles = QVBoxLayout()
        titles.addWidget(_label('ELEGOO cloud control', 'heading'))
        self.subtitle = _label('Stock-firmware control through ELEGOO\'s servers. The printer and this PC need internet access.', 'muted')
        self.subtitle.setWordWrap(True)
        titles.addWidget(self.subtitle)
        heading.addLayout(titles, 1)
        self.indicator = _label('')
        self.indicator.setObjectName('metric')
        heading.addWidget(self.indicator)
        outer.addLayout(heading)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._sign_in_page())
        self.pages.addWidget(self._dashboard_page())
        outer.addWidget(self.pages, 1)
        self._set_indicator('idle')

    def _sign_in_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 18, 0, 0)
        box = QFrame()
        box.setMaximumWidth(520)
        box.setObjectName('cloudSignIn')
        box.setStyleSheet('QFrame#cloudSignIn { border:1px solid #303a40; border-radius:6px; }')
        inner = QVBoxLayout(box)
        inner.setContentsMargins(20, 16, 20, 16)
        inner.addWidget(_label('SIGN IN', 'eyebrow'))
        note = _label('Use the ELEGOO account your printer is bound to (the one in the ELEGOO app). The password is '
                      'encrypted and sent only to ELEGOO; it is never saved. You stay signed in until you choose Sign out.', 'muted')
        note.setWordWrap(True)
        inner.addWidget(note)
        self.sign_in_tabs = QTabWidget()
        # Password
        pw = QWidget()
        form = QFormLayout(pw)
        self.pw_email = QLineEdit()
        self.pw_email.setPlaceholderText('you@example.com')
        self.pw_password = QLineEdit()
        self.pw_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_password.returnPressed.connect(self.sign_in_password)
        form.addRow('E-mail', self.pw_email)
        form.addRow('Password', self.pw_password)
        self.pw_button = _button('Sign in', self.sign_in_password, 'primary')
        form.addRow('', self.pw_button)
        self.sign_in_tabs.addTab(pw, 'Password')
        # E-mail code
        code = QWidget()
        cform = QFormLayout(code)
        email_row = QHBoxLayout()
        self.code_email = QLineEdit()
        self.code_email.setPlaceholderText('you@example.com')
        email_row.addWidget(self.code_email, 1)
        self.send_code_button = _button('Send code', self.send_code)
        email_row.addWidget(self.send_code_button)
        cform.addRow('E-mail', email_row)
        self.code_value = QLineEdit()
        self.code_value.setPlaceholderText('Code from the e-mail')
        self.code_value.setMaxLength(8)
        self.code_value.returnPressed.connect(self.sign_in_code)
        cform.addRow('Code', self.code_value)
        self.code_button = _button('Sign in', self.sign_in_code, 'primary')
        cform.addRow('', self.code_button)
        self.sign_in_tabs.addTab(code, 'Email code')
        inner.addWidget(self.sign_in_tabs)
        self.sign_in_message = _label('')
        self.sign_in_message.setWordWrap(True)
        self.sign_in_message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inner.addWidget(self.sign_in_message)
        layout.addWidget(box)
        layout.addStretch()
        import os
        for field in (self.pw_email, self.code_email):
            field.setText(self.matrix.email or os.environ.get('ELEGOO_EMAIL', ''))
        self.pw_password.setText(os.environ.get('ELEGOO_PASSWORD', ''))
        return page

    def _dashboard_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        self.account_label = _label('', 'muted')
        top.addWidget(self.account_label)
        top.addSpacing(16)
        self.printer_label = _label('Printer')
        top.addWidget(self.printer_label)
        self.printer_combo = QComboBox()
        self.printer_combo.setMinimumWidth(240)
        self.printer_combo.currentIndexChanged.connect(self._printer_chosen)
        top.addWidget(self.printer_combo)
        self.printer_name = _label('')
        top.addWidget(self.printer_name)
        top.addStretch()
        self.link_detail = _label('', 'muted')
        top.addWidget(self.link_detail)
        self.reconnect_button = _button('Reconnect', self.reconnect)
        self.reconnect_button.setToolTip('Drop the cloud connection and connect again.')
        top.addWidget(self.reconnect_button)
        self.sign_out_button = _button('Sign out', self.sign_out)
        top.addWidget(self.sign_out_button)
        layout.addLayout(top)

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
        self.refresh_button = _button('Refresh', lambda: self.refresh_status(include_attributes=True))
        grid.addWidget(self.refresh_button, len(rows) + 2, 0, 1, 2)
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
        self._set_ready(False)
        return page

    # ------------------------------------------------------------------ tabs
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

    # ------------------------------------------------------------------ plumbing
    def log(self, text):
        self.log_list.insertItem(0, datetime.now().strftime('%H:%M:%S  ') + text)
        while self.log_list.count() > 200:
            self.log_list.takeItem(self.log_list.count() - 1)

    def run(self, key, work, callback, quiet=False, on_error=None):
        if key in self.pending:
            return False
        self.pending[key] = (callback, quiet, on_error)
        def worker():
            try:
                self.events.done.emit(key, work(), None)
            except Exception as error:
                self.events.done.emit(key, None, error)
        threading.Thread(target=worker, daemon=True, name='cloud-' + key).start()
        return True

    def _finished(self, key, value, error):
        callback, quiet, on_error = self.pending.pop(key, (None, False, None))
        if error is not None:
            message = str(error) or type(error).__name__
            if on_error:
                on_error(error)
                return
            self.log(message)
            if isinstance(error, cloud.CloudAuthError) and not self.matrix.signed_in:
                self.show_sign_in('Your ELEGOO sign-in ended: ' + message)
                return
            if not quiet:
                QMessageBox.warning(self, 'Cloud control', message)
            return
        if callback:
            try:
                callback(value)
            except Exception as failure:
                self.log('Display error: ' + str(failure))

    def _set_indicator(self, state, detail=''):
        colour, text = INDICATOR.get(state, INDICATOR['idle'])
        self.indicator.setText(f'<span style="color:{colour}">●</span> {text}')
        self.indicator.setToolTip(detail or text)
        if hasattr(self, 'link_detail'):
            self.link_detail.setText(detail if state != 'connected' else '')

    def _link_state(self, link, state, text):
        if link is not self.link:
            return
        self.link_state = state
        self._set_indicator(state, text)
        self.log(text)
        self._set_ready(state == 'connected')
        if state == 'connected':
            self.refresh_status(include_attributes=not self.attrs)
        elif state == 'auth':
            self.start()

    def _set_ready(self, ready):
        for widget in self.connected_widgets:
            widget.setEnabled(ready)
        self.stop_motion_button.setEnabled(self.link is not None)
        if ready and self.status:
            self._apply_print_state(self.status)
        self._update_file_buttons()

    def _model(self):
        return self.printer.model if self.printer else cloud.DEFAULT_MACHINE_TYPE

    def send(self, key, message, after=None, quiet=False):
        if not self.link:
            QMessageBox.information(self, 'Cloud control', 'The printer is not connected yet. Wait for the green indicator.')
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

    # ------------------------------------------------------------------ visibility
    def set_page_visible(self, visible):
        self.page_visible = visible
        if visible and self.link_state == 'connected':
            self.refresh_status()
            self.status_timer.start(REFRESH_MS)
        elif not visible:
            self.status_timer.stop()

    # ------------------------------------------------------------------ session
    def start(self):
        """Restore the cached session silently, or show the sign-in form."""
        if self.problem:
            self.show_sign_in(self.problem)
            return
        if not self.matrix.signed_in:
            self.show_sign_in()
            return
        if self.restoring:
            return
        self.restoring = True
        self.pages.setCurrentIndex(1)
        self._update_account()
        self._set_indicator('connecting', 'Restoring your ELEGOO session…')
        def done(_):
            self.restoring = False
            self.log('Session restored (no password needed)')
            self._signed_in()
        def failed(error):
            self.restoring = False
            if isinstance(error, cloud.CloudAuthError):
                self.log(str(error))
                self.show_sign_in('Your saved ELEGOO session ended (it expired, or the account signed in somewhere else). Please sign in again.')
            else:
                self._set_indicator('offline', 'ELEGOO cloud unreachable; retrying in 30 s')
                self.log(str(error))
                self.retry_timer.start(RESTORE_RETRY_MS)
        self.run('restore', self.matrix.restore, done, on_error=failed)

    def _signed_in(self):
        self.pages.setCurrentIndex(1)
        self.sign_in_message.setText('')
        self.pw_password.clear()
        self.code_value.clear()
        self._update_account()
        self.token_timer.start(TOKEN_CHECK_MS)
        self.load_printers()

    def check_tokens(self):
        """Proactive refresh while running: renew the access token a day before it expires."""
        if not self.matrix.signed_in:
            return
        def done(refreshed):
            if refreshed:
                self.log('ELEGOO session renewed')
        def failed(error):
            if isinstance(error, cloud.CloudAuthError):
                self.show_sign_in('Your ELEGOO session could not be renewed. Please sign in again.')
            else:
                self.log('Token renewal postponed: ' + str(error))
        self.run('token', lambda: self.matrix.ensure_token(PROACTIVE_REFRESH_S), done, on_error=failed)

    def show_sign_in(self, message=''):
        self._close_link()
        self.token_timer.stop()
        self.pages.setCurrentIndex(0)
        self._set_indicator('auth' if self.matrix.signed_in or message else 'idle', message)
        self._set_sign_in_message(message, error=bool(message))

    def _set_sign_in_message(self, text, error=False):
        colour = '#f0b4ac' if error else '#97a4aa'
        self.sign_in_message.setStyleSheet(f'color:{colour}')
        self.sign_in_message.setText(text)

    def _update_account(self):
        self.account_label.setText('Signed in as ' + (self.matrix.email or 'ELEGOO account'))

    def _sign_in_failed(self, error):
        self._set_sign_in_message(str(error) or type(error).__name__, error=True)
        self.pw_button.setEnabled(True)
        self.code_button.setEnabled(True)

    def sign_in_password(self):
        email, password = self.pw_email.text().strip(), self.pw_password.text()
        if not email or not password:
            self._set_sign_in_message('Enter your e-mail and password.', error=True)
            return
        self.pw_button.setEnabled(False)
        self._set_sign_in_message('Signing in…')
        def done(_):
            self.pw_button.setEnabled(True)
            self.log('Signed in with password')
            self._signed_in()
        self.run('login', lambda: self.matrix.login(email, password), done, on_error=self._sign_in_failed)

    def send_code(self):
        email = self.code_email.text().strip()
        try:
            cloud.check_email(email)
        except ValueError as error:
            self._set_sign_in_message(str(error), error=True)
            return
        self.send_code_button.setEnabled(False)
        self._set_sign_in_message('Asking ELEGOO to e-mail a code…')
        def done(_):
            self._set_sign_in_message(f'Code sent to {email}. Check your inbox (and spam), then enter it above.')
            self.code_cooldown = CODE_COOLDOWN_S
            self._tick_cooldown()
            self.cooldown_timer.start(1000)
            self.code_value.setFocus()
        def failed(error):
            self.send_code_button.setEnabled(True)
            self._set_sign_in_message('Could not send the code: ' + (str(error) or type(error).__name__), error=True)
        self.run('send-code', lambda: self.matrix.send_email_code(email), done, on_error=failed)

    def _tick_cooldown(self):
        if self.code_cooldown <= 0:
            self.cooldown_timer.stop()
            self.send_code_button.setText('Send code')
            self.send_code_button.setEnabled(True)
            return
        self.send_code_button.setEnabled(False)
        self.send_code_button.setText(f'Resend in {self.code_cooldown}s')
        self.code_cooldown -= 1

    def sign_in_code(self):
        email, code = self.code_email.text().strip(), self.code_value.text().strip()
        self.code_button.setEnabled(False)
        self._set_sign_in_message('Signing in…')
        def done(_):
            self.code_button.setEnabled(True)
            self.log('Signed in with e-mail code')
            self._signed_in()
        self.run('login', lambda: self.matrix.login_with_code(email, code), done, on_error=self._sign_in_failed)

    def sign_out(self):
        if not self.confirm('Sign out', 'Sign out of ELEGOO cloud? Cloud control stops until you sign in again.'):
            return
        self._close_link()
        self.matrix.logout()
        self.printers = []
        self.printer_combo.blockSignals(True)
        self.printer_combo.clear()
        self.printer_combo.blockSignals(False)
        self.log('Signed out; cached session removed')
        self.show_sign_in()

    # ------------------------------------------------------------------ printers and connection
    def load_printers(self):
        def done(printers):
            self.printers = printers
            self.printer_combo.blockSignals(True)
            self.printer_combo.clear()
            for p in printers:
                self.printer_combo.addItem(f'{p.name} · {p.model}', p.serial)
            self.printer_combo.blockSignals(False)
            multiple = len(printers) > 1
            self.printer_combo.setVisible(multiple)
            self.printer_label.setVisible(multiple)
            if not printers:
                self._set_indicator('idle', 'No printer is bound to this ELEGOO account')
                self.log('No printer is bound to this account. Bind it in the ELEGOO app first.')
                return
            self.log(f'{len(printers)} printer(s) bound to this account')
            index = choose_printer(printers, self.settings.get(SETTING_PRINTER))
            self.printer_combo.blockSignals(True)
            self.printer_combo.setCurrentIndex(index)
            self.printer_combo.blockSignals(False)
            self._connect(printers[index])
        def failed(error):
            if isinstance(error, cloud.CloudAuthError) and not self.matrix.signed_in:
                self.show_sign_in('Your ELEGOO session expired. Please sign in again.')
            else:
                self._set_indicator('offline', 'Could not list printers; retrying in 30 s')
                self.log(str(error))
                QTimer.singleShot(RESTORE_RETRY_MS, lambda: self.matrix.signed_in and self.load_printers())
        self.run('printers', self.matrix.printers, done, on_error=failed)

    def _printer_chosen(self, index):
        if 0 <= index < len(self.printers) and self.printers[index] is not self.printer:
            self._connect(self.printers[index])

    def _connect(self, printer):
        """Open the background connection; no user action needed. CloudLink reconnects by itself."""
        self._close_link()
        self.printer = printer
        self.printer_name.setText('' if len(self.printers) > 1 else f'{printer.name} · {printer.model}')
        if self.settings.get(SETTING_PRINTER) != printer.serial:
            self.settings[SETTING_PRINTER] = printer.serial
            self.save_settings()
        self.device, self.job, self.attrs, self.status = {}, {}, {}, {}
        holder = {}
        def on_state(state, text):
            self.events.link_state.emit(holder.get('link'), state, text)
        link = self.link_factory(self.matrix, printer, on_state=on_state)
        holder['link'] = link
        self.link = link
        self.link_state = getattr(link, 'state', 'connecting')
        self._set_indicator('connecting', f'Connecting to {printer.name}…')
        if self.link_state == 'connected':
            self._link_state(link, 'connected', 'Connected through ELEGOO cloud')
        if self.page_visible:
            self.status_timer.start(REFRESH_MS)

    def reconnect(self):
        if self.link:
            self.log('Reconnecting…')
            self._set_indicator('connecting', 'Reconnecting…')
            self.link.reconnect()
        elif self.matrix.signed_in:
            self.start()

    def _close_link(self):
        self.status_timer.stop()
        link, self.link = self.link, None
        self.link_state = 'idle'
        if link:
            threading.Thread(target=link.close, daemon=True).start()
        if hasattr(self, 'connected_widgets'):
            self._set_ready(False)

    def refresh_status(self, include_attributes=False):
        if not self.link or self.link_state != 'connected':
            return
        link, model = self.link, self._model()
        want_attrs = include_attributes or not self.attrs
        def work():
            result = {'device': link.request(cloud.query(cloud.STATUS, model))['Data'],
                      'job': link.request(cloud.query(cloud.PRINT_STATUS, model))['Data']}
            if want_attrs:
                result['attrs'] = link.request(cloud.query(cloud.ATTRIBUTES, model))['Data']
            return result
        def done(values):
            if link is self.link:
                self._show_status(values)
        self.run('status', work, done, quiet=True)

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
        self._apply_print_state(s)

    def _apply_print_state(self, s):
        ready = self.link is not None and self.link_state == 'connected'
        for b in (self.up_button, self.down_button, self.home_button):
            b.setEnabled(ready and not s['printing'])
        for b in (self.pause_button, self.resume_button, self.stop_print_button):
            b.setEnabled(ready and s['printing'])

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

    # ------------------------------------------------------------------ lifecycle
    def shutdown(self):
        for timer in (self.status_timer, self.token_timer, self.retry_timer, self.cooldown_timer):
            timer.stop()
        link, self.link = self.link, None
        if link:
            link.close()


def choose_printer(printers, last_serial=None):
    """Index of the printer to auto-connect: the only one, else the last used, else the first."""
    for index, printer in enumerate(printers):
        if last_serial and printer.serial == last_serial:
            return index
    return 0
